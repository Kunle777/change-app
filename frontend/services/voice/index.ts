import { ExpoSpeechService } from './expoSpeechService';
import { ExpoTtsService } from './expoTtsService';
import { GeminiTtsService } from './geminiTtsService';
import { ProviderTtsService } from './providerTtsService';
import { TtsController } from './ttsController';
import type { SpeechService } from './types';
import type { TtsProvider } from './types';

export type {
  AutoSpeakTimingReport,
  ProcessingLocation,
  SpeechCapabilities,
  SpeechError,
  SpeechErrorCode,
  SpeechService,
  SpeechServiceOptions,
  SpeechState,
  SpeechTranscript,
  SpokenLanguageMode,
  TextToSpeechService,
  TtsCapabilities,
  TtsPlaybackMetrics,
  TtsPlaybackState,
  TtsProvider,
  Unsubscribe,
  VoicePlaybackService,
  VoiceTransport,
} from './types';
export { ExpoSpeechService } from './expoSpeechService';
export { ExpoTtsService } from './expoTtsService';
export { GeminiTtsService } from './geminiTtsService';
export { TTS_SAMPLE_TEXT } from './sampleText';
export {
  DEFAULT_RECOGNITION_LOCALE,
  languageSubtitle,
  pickEnglishLocale,
  resolveRecognitionLocale,
  ttsLanguagesFor,
} from './languages';
export { TtsController } from './ttsController';
export type { SpeakMessageOptions, TtsSnapshot, TtsStatus } from './ttsController';
export { DictationSession, DICTATION_COLLECT_MS } from './dictationSession';
export type { DictationCallbacks, DictationEvent } from './dictationSession';
export { TranscriptAccumulator } from './transcriptAccumulator';
export { friendlySpeechErrorMessage } from './speechErrors';
export { describeTtsFailure } from './ttsFailure';
export type { TtsFailureKind, TtsFailurePresentation } from './ttsFailure';

let sharedSpeech: SpeechService | null = null;
let sharedTts: TtsController | null = null;

/**
 * App-wide speech service. Screens subscribe to transcripts/errors through
 * this instance and never import a provider module directly, so swapping
 * providers touches only this factory.
 */
export function getSpeechService(): SpeechService {
  if (!sharedSpeech) sharedSpeech = new ExpoSpeechService();
  return sharedSpeech;
}

let ttsService: ProviderTtsService | null = null;

function getProviderTtsService(): ProviderTtsService {
  if (!ttsService) {
    ttsService = new ProviderTtsService(new ExpoTtsService(), new GeminiTtsService());
  }
  return ttsService;
}

/**
 * App-wide playback controller. Every screen speaks through this one
 * instance, which is what makes overlapping speech impossible.
 */
export function getTtsController(): TtsController {
  if (!sharedTts) {
    sharedTts = new TtsController(getProviderTtsService(), async () => {
      const speech = getSpeechService();
      if ((await speech.getState()) !== 'idle') speech.stop();
    });
  }
  return sharedTts;
}

export async function getSelectedTtsProvider(): Promise<TtsProvider> {
  return getProviderTtsService().getProvider();
}

export async function selectTtsProvider(provider: TtsProvider): Promise<void> {
  await getTtsController().stop();
  await getProviderTtsService().selectProvider(provider);
}
