import type { SpeechErrorCode } from './types';

/**
 * Calm, actionable wording for every speech failure. Pure function so the
 * exact user-facing copy is pinned by unit tests.
 */
export function friendlySpeechErrorMessage(code: SpeechErrorCode): string {
  switch (code) {
    case 'permission':
      return 'Microphone permission is needed to talk to Elvyn. You can enable it in Settings.';
    case 'no-speech':
      return "I didn't catch that. Please try again.";
    case 'network':
      return 'Speech recognition needs a connection. Please check yours and try again.';
    case 'busy':
      return 'Elvyn is still listening. Please wait a moment and try again.';
    case 'unavailable':
      return "Speech recognition isn't available on this device right now. Typing works fine instead.";
    case 'interrupted':
      return 'Listening was interrupted. Please try again.';
    case 'unknown':
    default:
      return 'Something went wrong with listening. Please try again.';
  }
}
