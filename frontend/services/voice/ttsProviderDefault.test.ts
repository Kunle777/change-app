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

import { getTtsProvider } from '../preferences';
import { ProviderTtsService } from './providerTtsService';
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
}

function buildService() {
  const device = new FakeTtsService('device');
  const gemini = new FakeTtsService('gemini');
  return { device, gemini, service: new ProviderTtsService(device, gemini) };
}

describe('TTS provider default', () => {
  beforeEach(() => {
    mockStore.clear();
    mockStorage.getItem.mockClear();
    mockStorage.setItem.mockClear();
  });

  it('defaults a fresh install with no saved preference to Gemini', async () => {
    await expect(getTtsProvider()).resolves.toBe('gemini');

    const { device, gemini, service } = buildService();
    await expect(service.getProvider()).resolves.toBe('gemini');
    service.speak('A reply.');
    await Promise.resolve();

    expect(gemini.calls).toEqual(['speak:A reply.']);
    expect(device.calls).toEqual([]);
  });

  it('preserves an explicit Device choice', async () => {
    mockStore.set('settings_tts_provider', JSON.stringify('device'));

    await expect(getTtsProvider()).resolves.toBe('device');

    const { device, gemini, service } = buildService();
    await expect(service.getProvider()).resolves.toBe('device');
    service.speak('A reply.');
    await Promise.resolve();

    expect(device.calls).toEqual(['speak:A reply.']);
    expect(gemini.calls).toEqual([]);
  });

  it('preserves an explicit Gemini choice', async () => {
    mockStore.set('settings_tts_provider', JSON.stringify('gemini'));

    const { device, gemini, service } = buildService();
    await expect(service.getProvider()).resolves.toBe('gemini');
    service.speak('A reply.');
    await Promise.resolve();

    expect(gemini.calls).toEqual(['speak:A reply.']);
    expect(device.calls).toEqual([]);
  });

  it.each([
    ['corrupt JSON', 'not-json{{{'],
    ['an unknown provider name', JSON.stringify('alexa')],
    ['a non-string value', JSON.stringify(42)],
  ])('falls back to Gemini when storage holds %s', async (_label, stored) => {
    mockStore.set('settings_tts_provider', stored);

    await expect(getTtsProvider()).resolves.toBe('gemini');

    const { device, gemini, service } = buildService();
    await expect(service.getProvider()).resolves.toBe('gemini');
    service.speak('A reply.');
    await Promise.resolve();

    expect(gemini.calls).toEqual(['speak:A reply.']);
    expect(device.calls).toEqual([]);
  });

  it('keeps an explicit Device choice across restarts', async () => {
    const first = buildService();
    await first.service.selectProvider('device');

    const second = buildService();
    await expect(second.service.getProvider()).resolves.toBe('device');
    second.service.speak('A reply.');
    await Promise.resolve();

    expect(second.device.calls).toEqual(['speak:A reply.']);
    expect(second.gemini.calls).toEqual([]);
  });

  it('does not write a preference while only reading the default', async () => {
    const { service } = buildService();
    await expect(service.getProvider()).resolves.toBe('gemini');

    expect(mockStorage.setItem).not.toHaveBeenCalled();
    expect(mockStore.has('settings_tts_provider')).toBe(false);
  });
});
