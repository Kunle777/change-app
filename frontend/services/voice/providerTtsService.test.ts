const mockStore = new Map<string, string>();
const mockStorage = {
  getItem: jest.fn(async (key: string) => mockStore.get(key) ?? null),
  setItem: jest.fn(async (key: string, value: string) => {
    mockStore.set(key, value);
  }),
};

jest.mock('@react-native-async-storage/async-storage', () => ({
  __esModule: true,
  default: mockStorage,
}));

import { ProviderTtsService } from './providerTtsService';
import { TTS_SAMPLE_TEXT } from './sampleText';
import type {
  TextToSpeechService,
  TtsCapabilities,
  TtsPlaybackMetrics,
  TtsPlaybackState,
} from './types';

class FakeTtsService implements TextToSpeechService {
  readonly calls: string[] = [];
  readonly providerName: string;
  private stateListeners = new Set<(state: TtsPlaybackState) => void>();
  private errorListeners = new Set<(message: string) => void>();

  constructor(name: string) {
    this.providerName = name;
  }

  speak(text: string): void {
    this.calls.push(`speak:${text}`);
    this.stateListeners.forEach((listener) => listener('speaking'));
  }

  async stop(): Promise<void> {
    this.calls.push('stop');
    this.stateListeners.forEach((listener) => listener('idle'));
  }

  async isSpeaking(): Promise<boolean> {
    return false;
  }

  async getCapabilities(): Promise<TtsCapabilities> {
    return {
      languages: ['en'],
      hasEnglishVoice: true,
      hasPidginVoice: false,
      pauseResume: false,
      processing: this.providerName === 'gemini' ? 'network' : 'on-device',
    };
  }

  getLastPlaybackMetrics(): TtsPlaybackMetrics | null {
    return null;
  }

  onState(listener: (state: TtsPlaybackState) => void): () => void {
    this.stateListeners.add(listener);
    return () => this.stateListeners.delete(listener);
  }

  onError(listener: (message: string) => void): () => void {
    this.errorListeners.add(listener);
    return () => this.errorListeners.delete(listener);
  }

  emitError(message: string): void {
    this.errorListeners.forEach((listener) => listener(message));
  }
}

describe('ProviderTtsService', () => {
  beforeEach(() => {
    mockStore.clear();
    mockStorage.getItem.mockClear();
    mockStorage.setItem.mockClear();
  });

  it('restores the saved provider and routes subsequent replies to it', async () => {
    mockStore.set('settings_tts_provider', JSON.stringify('gemini'));
    const device = new FakeTtsService('device');
    const gemini = new FakeTtsService('gemini');
    const service = new ProviderTtsService(device, gemini);

    await expect(service.getProvider()).resolves.toBe('gemini');
    service.speak('A reply.');
    await Promise.resolve();

    expect(device.calls).toEqual([]);
    expect(gemini.calls).toEqual(['speak:A reply.']);
  });

  it('preserves the Gemini selection after a playback failure ("Keep Gemini")', async () => {
    const device = new FakeTtsService('device');
    const gemini = new FakeTtsService('gemini');
    const service = new ProviderTtsService(device, gemini);
    await service.selectProvider('gemini');
    mockStorage.setItem.mockClear();

    const error = new Promise<string>((resolve) => {
      service.onError(resolve);
    });
    service.speak('A reply.');
    await Promise.resolve();
    gemini.emitError('Gemini voice is temporarily rate-limited.');

    await expect(error).resolves.toContain('rate-limited');
    // Dismissing the error ("Keep Gemini") writes nothing: selection stays.
    await expect(service.getProvider()).resolves.toBe('gemini');
    expect(mockStorage.setItem).not.toHaveBeenCalled();
    expect(mockStore.get('settings_tts_provider')).toBe(JSON.stringify('gemini'));
  });

  it('uses a test-only provider override without changing the saved selection', async () => {
    const device = new FakeTtsService('device');
    const gemini = new FakeTtsService('gemini');
    const service = new ProviderTtsService(device, gemini);
    await service.selectProvider('gemini');

    service.speak(TTS_SAMPLE_TEXT, 'device');
    await Promise.resolve();

    expect(device.calls).toContain(`speak:${TTS_SAMPLE_TEXT}`);
    await expect(service.getProvider()).resolves.toBe('gemini');
    expect(mockStorage.setItem).toHaveBeenCalledWith(
      'settings_tts_provider',
      JSON.stringify('gemini'),
    );
    const restarted = new ProviderTtsService(
      new FakeTtsService('device-restarted'),
      new FakeTtsService('gemini-restarted'),
    );
    await expect(restarted.getProvider()).resolves.toBe('gemini');
  });

  it('sends the identical synthetic sentence to each selectable engine', async () => {
    const device = new FakeTtsService('device');
    const gemini = new FakeTtsService('gemini');
    const service = new ProviderTtsService(device, gemini);
    await service.getProvider();

    service.speak(TTS_SAMPLE_TEXT, 'device');
    await Promise.resolve();
    service.speak(TTS_SAMPLE_TEXT, 'gemini');
    await Promise.resolve();

    expect(device.calls).toContain(`speak:${TTS_SAMPLE_TEXT}`);
    expect(gemini.calls).toContain(`speak:${TTS_SAMPLE_TEXT}`);
  });

  it('stops both engines so switching or microphone handoff cancels active playback', async () => {
    const device = new FakeTtsService('device');
    const gemini = new FakeTtsService('gemini');
    const service = new ProviderTtsService(device, gemini);
    service.speak('Reply.');
    await Promise.resolve();

    await service.stop();

    expect(device.calls).toContain('stop');
    expect(gemini.calls).toContain('stop');
  });
});
