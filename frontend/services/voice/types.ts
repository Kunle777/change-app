/**
 * Provider-independent voice contracts for ELVYN.
 *
 * Speech recognition runs through {@link SpeechService}; the only
 * implementation today is the on-device Expo adapter. Swapping providers
 * means adding another SpeechService — chat and capture UI never import
 * a provider module directly.
 *
 * The TTS / playback / transport contracts below are seams for later
 * voice stages. They are intentionally unimplemented: this stage ships
 * speech-to-text only.
 */

/** Lifecycle of a listening session, normalized across providers. */
export type SpeechState = 'idle' | 'starting' | 'listening' | 'stopping';

/** One transcription update; interim updates precede a final one. */
export type SpeechTranscript = {
  text: string;
  isFinal: boolean;
  /** 0..1, or -1 when the provider reports no confidence. */
  confidence: number;
};

/** Normalized failure reasons; see speechErrors for user wording. */
export type SpeechErrorCode =
  | 'permission'
  | 'no-speech'
  | 'network'
  | 'busy'
  | 'unavailable'
  | 'interrupted'
  | 'unknown';

export type SpeechError = {
  code: SpeechErrorCode;
  /** Raw provider detail for logging; never shown to users directly. */
  detail?: string;
};

export type SpeechServiceOptions = {
  /** BCP-47 language tag; provider default when omitted. */
  lang?: string;
  /** Interim (partial) results in addition to finals. Default true. */
  interimResults?: boolean;
  /** Keep listening until stopped instead of one utterance. Default true. */
  continuous?: boolean;
  /**
   * Ask the recognizer to follow the speaker across locales when the
   * platform supports it. Only ever yields OS-supported locales; it can
   * switch English variants, never an unsupported language.
   */
  detectLanguage?: boolean;
  /** BCP-47 locales detection may switch between, when supported. */
  allowedLanguages?: string[];
};

/** Where a provider turns speech into results. Honest per provider. */
export type ProcessingLocation = 'on-device' | 'network' | 'mixed' | 'unknown';

/** Product-level spoken-language preference. English is the default. */
export type SpokenLanguageMode = 'english' | 'pidgin' | 'follow-me';

/**
 * What a recognition provider can actually do, probed at runtime. The UI
 * offers language choices from these values, never from assumptions.
 */
export type SpeechCapabilities = {
  /** BCP-47 locales the recognizer supports (may be empty on old OS). */
  locales: string[];
  /** Locales installed for offline use (may be empty). */
  installedLocales: string[];
  supportsLocaleSelection: boolean;
  supportsLanguageDetection: boolean;
  supportsCodeSwitching: boolean;
  /** True utterance streaming, as opposed to stop-and-return. */
  streaming: boolean;
  processing: ProcessingLocation;
  /** Native service packages backing recognition, when known. */
  services: string[];
};

/** What a TTS provider can actually do, probed at runtime. */
export type TtsCapabilities = {
  /** BCP-47 languages with at least one installed voice. */
  languages: string[];
  hasEnglishVoice: boolean;
  hasPidginVoice: boolean;
  pauseResume: boolean;
  processing: ProcessingLocation;
};

export type Unsubscribe = () => void;

/**
 * Audio capture + speech recognition behind one interface.
 * Implementations must never persist raw audio and must surface
 * failures through onError rather than throwing asynchronously.
 */
export interface SpeechService {
  readonly providerName: string;
  requestPermissions(): Promise<boolean>;
  start(options?: SpeechServiceOptions): void;
  /** Finish gracefully; the provider emits any final transcript. */
  stop(): void;
  /** Cancel immediately; no transcript is expected afterwards. */
  abort(): void;
  getState(): Promise<SpeechState>;
  getCapabilities(): Promise<SpeechCapabilities>;
  onTranscript(listener: (transcript: SpeechTranscript) => void): Unsubscribe;
  onError(listener: (error: SpeechError) => void): Unsubscribe;
  onStateChange(listener: (state: SpeechState) => void): Unsubscribe;
}

/** Playback state of one TTS utterance, normalized across providers. */
export type TtsPlaybackState = 'idle' | 'speaking' | 'error';

export type TtsProvider = 'device' | 'gemini';

export type TtsPlaybackMetrics = {
  provider: TtsProvider;
  modelOrVoice: string;
  locale: string;
  latencyMs: number | null;
  audioDurationMs: number | null;
  error: string | null;
};

/** Pipeline stage where an auto-speak timing run failed. */
export type TtsTimingStage = 'trigger' | 'request' | 'playback';

/**
 * Privacy-safe auto-speak timing: stage stamps, durations, and lengths
 * only. Never carries message text, transcripts, prompts, or audio.
 * Every stamp and duration is measured with Date.now() between real
 * events. Audible sound itself is NOT measured: playbackStartAt is the
 * measured player-start signal, and audible sound follows it (estimate).
 */
export type AutoSpeakTimingReport = {
  messageId: string;
  recordedAt: string;
  provider: TtsProvider | null;
  chunkCount: number | null;
  fullTextLength: number;
  spokenTextLength: number;
  conciseApplied: boolean;
  chatCompleteAt: number;
  triggerAt: number;
  requestStartAt: number | null;
  responseReceivedAt: number | null;
  playbackStartAt: number | null;
  triggerDelayMs: number;
  /** Null for on-device voices, which make no network request. */
  requestMs: number | null;
  prepareMs: number | null;
  totalToPlaybackSignalMs: number | null;
  errorStage: TtsTimingStage | null;
  /** Error NAME only, never the message. */
  errorName: string | null;
};

/**
 * Spoken ELVYN replies. Implementations speak callers' text as-is and
 * must never persist generated audio. Single-speech (stop-before-speak)
 * is enforced by the controller, not by each screen.
 */
export interface TextToSpeechService {
  readonly providerName: string;
  /** Speaks the full text; long input may be chunked internally. */
  speak(text: string, provider?: TtsProvider): void;
  /** Interrupts speech and clears anything queued. Always safe to call. */
  stop(): Promise<void>;
  isSpeaking(): Promise<boolean>;
  getCapabilities(): Promise<TtsCapabilities>;
  getLastPlaybackMetrics(provider?: TtsProvider): TtsPlaybackMetrics | null;
  onState(listener: (state: TtsPlaybackState) => void): Unsubscribe;
  onError(listener: (message: string) => void): Unsubscribe;
}

/** @futureStage Voice playback: plays recorded or synthesized audio. */
export interface VoicePlaybackService {
  play(uri: string): Promise<void>;
  pause(): Promise<void>;
  stop(): Promise<void>;
}

/** @futureStage Real-time transport: two-way conversational voice. */
export interface VoiceTransport {
  connect(): Promise<void>;
  sendAudio(chunk: Uint8Array): void;
  onAudio(listener: (chunk: Uint8Array) => void): Unsubscribe;
  disconnect(): Promise<void>;
}
