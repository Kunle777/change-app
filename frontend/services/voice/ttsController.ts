import type {
  TextToSpeechService,
  TtsCapabilities,
  TtsPlaybackMetrics,
  TtsPlaybackState,
  TtsProvider,
} from './types';
import { beginAutoSpeakTiming, cancelAutoSpeakTiming } from './ttsLatency';
import { conciseSpokenText, speakableText } from './ttsText';

export type TtsStatus = 'idle' | 'loading' | 'speaking' | 'error';

export type SpeakMessageOptions = {
  /**
   * Speak an extractive shortened variant. Only the auto-speak path sets
   * this; manual reads, samples, and breakdowns always speak the full text.
   */
  conciseSpoken?: boolean;
  /** Epoch-ms when the assistant reply completed; starts latency timing. */
  chatCompleteAt?: number;
};

export type TtsSnapshot = {
  status: TtsStatus;
  activeId: string | null;
  error: string | null;
};

const IDLE: TtsSnapshot = { status: 'idle', activeId: null, error: null };

/**
 * Single-speech playback coordinator. Every speak stops the previous
 * utterance first, so responses can never overlap no matter how many
 * screens share the controller. Imports no native modules, so the full
 * state machine is unit-testable with a fake service.
 */
export class TtsController {
  private snapshot: TtsSnapshot = IDLE;
  private listeners = new Set<(snapshot: TtsSnapshot) => void>();
  private failureListeners = new Set<(message: string, activeId: string | null) => void>();
  private offState: () => void;
  private offError: () => void;
  private disposed = false;

  constructor(
    private readonly service: TextToSpeechService,
    private readonly quietOthers?: () => Promise<void>,
  ) {
    this.offState = service.onState((state) => this.handleServiceState(state));
    this.offError = service.onError((message) => {
      this.failureListeners.forEach((listener) => listener(message, this.snapshot.activeId));
      this.set({ status: 'error', activeId: this.snapshot.activeId, error: message });
    });
  }

  getCapabilities(): Promise<TtsCapabilities> {
    return this.service.getCapabilities();
  }

  getLastPlaybackMetrics(provider?: TtsProvider): TtsPlaybackMetrics | null {
    return this.service.getLastPlaybackMetrics(provider);
  }

  getSnapshot(): TtsSnapshot {
    return this.snapshot;
  }

  onChange(listener: (snapshot: TtsSnapshot) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  onFailure(listener: (message: string, activeId: string | null) => void): () => void {
    this.failureListeners.add(listener);
    return () => this.failureListeners.delete(listener);
  }

  /**
   * Reads one message aloud, stopping anything already playing.
   * Returns 'empty' (speaking nothing) when no words survive cleanup.
   * The caller's text is never modified; shortening applies only to the
   * string handed to the speech service.
   */
  async speakMessage(
    id: string,
    rawText: string,
    provider?: TtsProvider,
    options?: SpeakMessageOptions,
  ): Promise<'started' | 'empty'> {
    if (this.disposed) return 'empty';
    const clean = speakableText(rawText);
    if (!clean) return 'empty';
    const spoken = options?.conciseSpoken ? conciseSpokenText(clean) : clean;
    if (options?.chatCompleteAt !== undefined) {
      beginAutoSpeakTiming({
        messageId: id,
        chatCompleteAt: options.chatCompleteAt,
        fullTextLength: clean.length,
        spokenTextLength: spoken.length,
        conciseApplied: spoken !== clean,
      });
    }
    // The microphone must never hear our own speaker, whatever screen
    // started listening — this choke point covers every speak path.
    await this.quietOthers?.();
    await this.service.stop();
    if (this.disposed) return 'empty';
    this.set({ status: 'loading', activeId: id, error: null });
    this.service.speak(spoken, provider);
    return 'started';
  }

  async stop(): Promise<void> {
    cancelAutoSpeakTiming();
    await this.service.stop();
    this.set(IDLE);
  }

  dispose(): void {
    this.disposed = true;
    this.offState();
    this.offError();
    this.listeners.clear();
    this.failureListeners.clear();
  }

  private handleServiceState(state: TtsPlaybackState): void {
    if (state === 'speaking') {
      this.set({ ...this.snapshot, status: 'speaking' });
    } else if (state === 'error') {
      this.set({ ...this.snapshot, status: 'error', activeId: null });
    } else {
      this.set(IDLE);
    }
  }

  private set(next: TtsSnapshot): void {
    this.snapshot = next;
    this.listeners.forEach((listener) => listener(next));
  }
}
