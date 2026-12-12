import { friendlySpeechErrorMessage } from './speechErrors';
import type { SpeechErrorCode } from './types';

describe('friendlySpeechErrorMessage', () => {
  const cases: Array<[SpeechErrorCode, string]> = [
    ['permission', 'Microphone permission is needed to talk to Elvyn. You can enable it in Settings.'],
    ['no-speech', "I didn't catch that. Please try again."],
    ['network', 'Speech recognition needs a connection. Please check yours and try again.'],
    ['busy', 'Elvyn is still listening. Please wait a moment and try again.'],
    [
      'unavailable',
      "Speech recognition isn't available on this device right now. Typing works fine instead.",
    ],
    ['interrupted', 'Listening was interrupted. Please try again.'],
    ['unknown', 'Something went wrong with listening. Please try again.'],
  ];

  it.each(cases)('maps %s to calm actionable copy', (code, expected) => {
    expect(friendlySpeechErrorMessage(code)).toBe(expected);
  });
});
