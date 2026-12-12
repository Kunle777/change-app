import type {
  SpeechCapabilities,
  SpokenLanguageMode,
  TtsCapabilities,
} from './types';

/** Recognition locale when the device reports nothing usable. */
export const DEFAULT_RECOGNITION_LOCALE = 'en-US';

/** English locales worth preferring, best first, when several match. */
const ENGLISH_LOCALE_ORDER = ['en-ng', 'en-gb', 'en-us'] as const;

/**
 * Best English recognition locale from a provider list, or the default
 * when nothing English is reported. Pure and unit-tested.
 */
export function pickEnglishLocale(locales: string[]): string {
  const normalized = locales.map((locale) => locale.toLowerCase().replace(/_/g, '-'));
  for (const wanted of ENGLISH_LOCALE_ORDER) {
    const hit = locales[normalized.indexOf(wanted)];
    if (hit) return hit;
  }
  const anyEnglish = locales[normalized.findIndex((locale) => locale.startsWith('en'))];
  return anyEnglish ?? DEFAULT_RECOGNITION_LOCALE;
}

export type ResolvedRecognition = {
  /** BCP-47 locale to start recognition with. Always a real locale. */
  locale: string;
  /** False when the preference fell back to another language. */
  exact: boolean;
  /** Whether to ask the recognizer to follow the speaker's locale. */
  detectLanguage: boolean;
  /** Locales detection may switch between, when enabled. */
  allowedLanguages?: string[];
};

/**
 * Maps a language preference onto what the provider can actually do.
 * Pidgin has no OS recognition locale, so it honestly resolves to the
 * best English locale with exact: false — the recognizer hears English
 * and does its best with mixed speech. Follow-me adds locale detection
 * only when the provider exposes the mechanism.
 */
export function resolveRecognitionLocale(
  mode: SpokenLanguageMode,
  capabilities: SpeechCapabilities,
): ResolvedRecognition {
  const locale = capabilities.supportsLocaleSelection
    ? pickEnglishLocale(capabilities.locales)
    : DEFAULT_RECOGNITION_LOCALE;
  if (mode === 'follow-me' && capabilities.supportsLanguageDetection) {
    const english = capabilities.locales.filter((candidate) =>
      candidate.toLowerCase().startsWith('en'),
    );
    return {
      locale,
      exact: true,
      detectLanguage: true,
      allowedLanguages: english.length > 0 ? english : undefined,
    };
  }
  return { locale, exact: mode !== 'pidgin', detectLanguage: false };
}

/**
 * Preferred TTS voice languages for a mode, best first. Pidgin has no
 * device voice, so it shares the English order: the same warm voice
 * reads everything until a real Pidgin voice can be probed.
 */
export function ttsLanguagesFor(mode: SpokenLanguageMode): readonly string[] {
  void mode;
  return ['en-ng', 'en-gb', 'en'];
}

/**
 * Honest one-line status for a language row in settings. Capabilities
 * still loading reads as "Checking…", never as supported.
 */
export function languageSubtitle(
  mode: SpokenLanguageMode,
  stt: SpeechCapabilities | null,
  tts: TtsCapabilities | null,
): string {
  if (!stt || !tts) return 'Checking this device…';
  if (mode === 'english') {
    if (!tts.hasEnglishVoice) return 'No English voice installed';
    return 'Fully supported';
  }
  if (mode === 'pidgin') {
    if (tts.hasPidginVoice) return 'Pidgin voice installed';
    return 'Falls back to English speech for now';
  }
  if (!stt.supportsLanguageDetection) return 'Follows English speech only';
  return 'Follows your English speech';
}
