import { useSpeechRecognitionEvent } from 'expo-speech-recognition';

import { getSpeechService } from './voice';
import type { SpeechServiceOptions } from './voice';

export async function requestSpeechPermissions(): Promise<boolean> {
  return getSpeechService().requestPermissions();
}

export function startListening(options?: SpeechServiceOptions) {
  getSpeechService().start({
    lang: 'en-US',
    interimResults: true,
    continuous: true,
    ...options,
  });
}

export function stopListening() {
  getSpeechService().stop();
}

export { useSpeechRecognitionEvent };
