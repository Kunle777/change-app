import AsyncStorage from '@react-native-async-storage/async-storage';
import type {
  AutoSpeakTimingReport,
  SpokenLanguageMode,
  TtsPlaybackMetrics,
  TtsProvider,
} from './voice/types';

// Same key the old Settings screen used, so an existing choice carries over.
const DEFAULT_PRIORITY_KEY = 'settings_default_priority';
const AUTO_SPEAK_KEY = 'settings_auto_speak';
const SPOKEN_LANGUAGE_KEY = 'settings_spoken_language';
const TTS_PROVIDER_KEY = 'settings_tts_provider';
const TTS_SAMPLE_REPORT_KEY = 'settings_tts_sample_report';
const TTS_TIMING_KEY = 'settings_tts_last_timing';

export async function getDefaultPriorityReminder(): Promise<boolean> {
  try {
    const raw = await AsyncStorage.getItem(DEFAULT_PRIORITY_KEY);
    return raw !== null && JSON.parse(raw) === true;
  } catch {
    return false;
  }
}

export async function setDefaultPriorityReminder(value: boolean): Promise<void> {
  await AsyncStorage.setItem(DEFAULT_PRIORITY_KEY, JSON.stringify(value));
}

/**
 * Reads Elvyn's replies aloud automatically. On by default: a missing or
 * unreadable preference resolves to true, while an explicitly stored
 * false is always honored. Never writes here, so reading cannot opt a
 * user back in.
 */
export async function getAutoSpeak(): Promise<boolean> {
  try {
    const raw = await AsyncStorage.getItem(AUTO_SPEAK_KEY);
    if (raw === null) return true;
    return JSON.parse(raw) !== false;
  } catch {
    return true;
  }
}

export async function setAutoSpeak(value: boolean): Promise<void> {
  await AsyncStorage.setItem(AUTO_SPEAK_KEY, JSON.stringify(value));
}

const SPOKEN_LANGUAGES: SpokenLanguageMode[] = ['english', 'pidgin', 'follow-me'];

/** Spoken-language preference for voice input and playback. English default. */
export async function getSpokenLanguage(): Promise<SpokenLanguageMode> {
  try {
    const raw = await AsyncStorage.getItem(SPOKEN_LANGUAGE_KEY);
    const parsed: unknown = raw === null ? null : JSON.parse(raw);
    return typeof parsed === 'string' && SPOKEN_LANGUAGES.includes(parsed as SpokenLanguageMode)
      ? (parsed as SpokenLanguageMode)
      : 'english';
  } catch {
    return 'english';
  }
}

export async function setSpokenLanguage(value: SpokenLanguageMode): Promise<void> {
  await AsyncStorage.setItem(SPOKEN_LANGUAGE_KEY, JSON.stringify(value));
}

const TTS_PROVIDERS: TtsProvider[] = ['device', 'gemini'];

export async function getTtsProvider(): Promise<TtsProvider> {
  try {
    const raw = await AsyncStorage.getItem(TTS_PROVIDER_KEY);
    const parsed: unknown = raw === null ? null : JSON.parse(raw);
    // Gemini (Kore) is the default: new installs and missing/corrupt
    // preferences speak with Gemini. An explicit 'device' choice is
    // preserved; switching back to device is always user-initiated.
    return typeof parsed === 'string' && TTS_PROVIDERS.includes(parsed as TtsProvider)
      ? (parsed as TtsProvider)
      : 'gemini';
  } catch {
    return 'gemini';
  }
}

export async function setTtsProvider(value: TtsProvider): Promise<void> {
  await AsyncStorage.setItem(TTS_PROVIDER_KEY, JSON.stringify(value));
}

export type TtsSampleReport = TtsPlaybackMetrics & { recordedAt: string };
export type TtsSampleReports = Partial<Record<TtsProvider, TtsSampleReport>>;

export async function getTtsSampleReports(): Promise<TtsSampleReports> {
  try {
    const raw = await AsyncStorage.getItem(TTS_SAMPLE_REPORT_KEY);
    const parsed: unknown = raw === null ? null : JSON.parse(raw);
    if (typeof parsed !== 'object' || parsed === null) return {};
    return parsed as TtsSampleReports;
  } catch {
    return {};
  }
}

export async function saveTtsSampleReport(
  provider: TtsProvider,
  metrics: TtsPlaybackMetrics,
): Promise<void> {
  const reports = await getTtsSampleReports();
  reports[provider] = { ...metrics, recordedAt: new Date().toISOString() };
  await AsyncStorage.setItem(TTS_SAMPLE_REPORT_KEY, JSON.stringify(reports));
}

/**
 * Last auto-speak timing run (stage stamps and durations only, no text).
 * Persisted so a real-device test can be inspected in Voice settings.
 */
export async function getLastTtsTiming(): Promise<AutoSpeakTimingReport | null> {
  try {
    const raw = await AsyncStorage.getItem(TTS_TIMING_KEY);
    if (raw === null) return null;
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== 'object' || parsed === null) return null;
    return parsed as AutoSpeakTimingReport;
  } catch {
    return null;
  }
}

export async function saveLastTtsTiming(report: AutoSpeakTimingReport): Promise<void> {
  await AsyncStorage.setItem(TTS_TIMING_KEY, JSON.stringify(report));
}
