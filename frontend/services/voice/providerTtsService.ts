import { getTtsProvider, setTtsProvider } from '../preferences';
import type {
  TextToSpeechService,
  TtsCapabilities,
  TtsPlaybackMetrics,
  TtsPlaybackState,
  TtsProvider,
  Unsubscribe,
} from './types';
import { voiceDiagnostic } from './voiceDiagnostics';

/**
 * Keeps the app-wide TTS interface stable while routing each utterance to
 * the user's persisted provider (or an explicit provider for settings tests).
 */
export class ProviderTtsService implements TextToSpeechService {
  readonly providerName = 'provider-independent';

  private readonly services: Record<TtsProvider, TextToSpeechService>;
  private selectedProvider: TtsProvider = 'device';
  private activeProvider: TtsProvider = 'device';
  private request = 0;
  private stateListeners = new Set<(state: TtsPlaybackState) => void>();
  private errorListeners = new Set<(message: string) => void>();
  private ready: Promise<void>;

  constructor(device: TextToSpeechService, gemini: TextToSpeechService) {
    this.services = { device, gemini };
    this.ready = getTtsProvider().then((provider) => {
      this.selectedProvider = provider;
      this.activeProvider = provider;
    });

    (Object.entries(this.services) as Array<[TtsProvider, TextToSpeechService]>).forEach(
      ([provider, service]) => {
        service.onState((state) => {
          if (provider === this.activeProvider) {
            this.stateListeners.forEach((listener) => listener(state));
          }
        });
        service.onError((message) => {
          if (provider === this.activeProvider) {
            this.errorListeners.forEach((listener) => listener(message));
          }
        });
      },
    );
  }

  async selectProvider(provider: TtsProvider): Promise<void> {
    await this.ready;
    await setTtsProvider(provider);
    this.request++;
    this.selectedProvider = provider;
    this.activeProvider = provider;
    voiceDiagnostic('tts.provider.selected', { provider });
  }

  async getProvider(): Promise<TtsProvider> {
    await this.ready;
    return this.selectedProvider;
  }

  speak(text: string, provider?: TtsProvider): void {
    const request = ++this.request;
    void this.ready.then(() => {
      if (request !== this.request) return;
      this.activeProvider = provider ?? this.selectedProvider;
      voiceDiagnostic('tts.provider.dispatch', {
        selectedProvider: this.selectedProvider,
        requestedProvider: provider ?? 'selected',
        activeProvider: this.activeProvider,
      });
      this.services[this.activeProvider].speak(text);
    }).catch((error: unknown) => {
      voiceDiagnostic('tts.provider.dispatch_error', {
        errorName: error instanceof Error ? error.name : 'NonError',
      });
      this.errorListeners.forEach((listener) => {
        listener(error instanceof Error ? error.message : 'Could not load the saved voice provider.');
      });
      this.stateListeners.forEach((listener) => listener('error'));
    });
  }

  async stop(): Promise<void> {
    this.request++;
    await Promise.all([
      this.services.device.stop(),
      this.services.gemini.stop(),
    ]);
  }

  async isSpeaking(): Promise<boolean> {
    await this.ready;
    return this.services[this.activeProvider].isSpeaking();
  }

  async getCapabilities(): Promise<TtsCapabilities> {
    await this.ready;
    return this.services[this.selectedProvider].getCapabilities();
  }

  getLastPlaybackMetrics(provider?: TtsProvider): TtsPlaybackMetrics | null {
    return this.services[provider ?? this.activeProvider].getLastPlaybackMetrics();
  }

  onState(listener: (state: TtsPlaybackState) => void): Unsubscribe {
    this.stateListeners.add(listener);
    return () => this.stateListeners.delete(listener);
  }

  onError(listener: (message: string) => void): Unsubscribe {
    this.errorListeners.add(listener);
    return () => this.errorListeners.delete(listener);
  }
}
