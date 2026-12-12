import type { Voice } from 'expo-speech';

/** Slightly under full rate: calm coach pacing without sounding slowed. */
export const TTS_RATE = 0.95;
/** Platform default pitch: the most natural option per device voice. */
export const TTS_PITCH = 1.0;

/**
 * Preferred English locales for Elvyn's voice, best first. A Nigerian
 * English voice keeps Elvyn's home accent when the device has one
 * installed; otherwise the closest natural English voice wins.
 */
export const DEFAULT_COACH_VOICE_LANGUAGES = ['en-ng', 'en-gb', 'en'] as const;

/**
 * Picks one stable voice identifier from the device list, or undefined
 * to let the platform choose its default. Pure so the preference order
 * is pinned by unit tests; devices without any English voice fall back
 * to the system default rather than failing.
 */
export function pickCoachVoice(
  voices: Voice[],
  preferred: readonly string[] = DEFAULT_COACH_VOICE_LANGUAGES,
): string | undefined {
  const normalized = voices.map((voice) => ({
    voice,
    lang: voice.language.toLowerCase().replace(/_/g, '-'),
  }));
  for (const wanted of preferred) {
    const group = normalized.filter(
      ({ lang }) => lang === wanted || (wanted === 'en' && lang.startsWith('en')),
    );
    if (group.length === 0) continue;
    const enhanced = group.find(({ voice }) => String(voice.quality) === 'Enhanced');
    return (enhanced ?? group[0]).voice.identifier;
  }
  return undefined;
}
