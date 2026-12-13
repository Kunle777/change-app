import { suggestionToPrefill } from './taskPrefill';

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
