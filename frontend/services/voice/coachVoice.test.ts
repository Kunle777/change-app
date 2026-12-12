import type { Voice } from 'expo-speech';

import { pickCoachVoice } from './coachVoice';

function voice(identifier: string, language: string, quality: 'Default' | 'Enhanced'): Voice {
  return { identifier, name: identifier, language, quality: quality as Voice['quality'] };
}

describe('pickCoachVoice', () => {
  it('prefers a Nigerian English voice', () => {
    const voices = [
      voice('en-us-1', 'en-US', 'Default'),
      voice('en-ng-1', 'en-NG', 'Default'),
      voice('en-gb-1', 'en-GB', 'Default'),
    ];
    expect(pickCoachVoice(voices)).toBe('en-ng-1');
  });

  it('falls back to British English, then any English', () => {
    expect(
      pickCoachVoice([voice('us', 'en-US', 'Default'), voice('gb', 'en-GB', 'Default')]),
    ).toBe('gb');
    expect(pickCoachVoice([voice('us', 'en-US', 'Default')])).toBe('us');
  });

  it('prefers enhanced quality within the winning language', () => {
    const voices = [
      voice('ng-basic', 'en-NG', 'Default'),
      voice('ng-hd', 'en-NG', 'Enhanced'),
    ];
    expect(pickCoachVoice(voices)).toBe('ng-hd');
  });

  it('matches underscore locale tags', () => {
    expect(pickCoachVoice([voice('ng', 'en_NG', 'Default')])).toBe('ng');
  });

  it('returns undefined when no English voice exists', () => {
    expect(pickCoachVoice([voice('yo', 'yo-NG', 'Default')])).toBeUndefined();
    expect(pickCoachVoice([])).toBeUndefined();
  });

  it('honors an explicit preference order', () => {
    const voices = [
      voice('ng', 'en-NG', 'Default'),
      voice('us', 'en-US', 'Default'),
    ];
    expect(pickCoachVoice(voices, ['en-us', 'en-ng'])).toBe('us');
  });
});
