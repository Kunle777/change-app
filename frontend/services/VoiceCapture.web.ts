import type { useSpeechRecognitionEvent as useNativeSpeechRecognitionEvent } from 'expo-speech-recognition';
import type { SpeechServiceOptions } from './voice';

export async function requestSpeechPermissions(): Promise<boolean> {
  return false;
}

export function startListening(_options?: SpeechServiceOptions): void {}

export function stopListening(): void {}

export const useSpeechRecognitionEvent: typeof useNativeSpeechRecognitionEvent = () => {};
