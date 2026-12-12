jest.mock('expo-audio', () => ({
  createAudioPlayer: jest.fn(),
  setAudioModeAsync: jest.fn().mockResolvedValue(undefined),
}));
jest.mock('../api', () => ({ API_BASE_URL: 'https://api.example.test' }));
jest.mock('../supabase', () => ({
  getAuthHeader: jest.fn().mockResolvedValue({
    Authorization: 'Bearer test-token',
    'Content-Type': 'application/json',
  }),
}));
jest.mock('../preferences', () => ({
  getSpokenLanguage: jest.fn().mockResolvedValue('english'),
}));

import { createAudioPlayer } from 'expo-audio';
import { GeminiTtsService } from './geminiTtsService';
import { TTS_SAMPLE_TEXT } from './sampleText';

type PlayerStatus = { playing: boolean; didJustFinish: boolean; error: string | null };
type StatusListener = (status: PlayerStatus) => void;

const mockPlayer = {
  playing: false,
  addListener: jest.fn((_event: string, listener: StatusListener) => {
    mockStatusListener = listener;
    return { remove: jest.fn() };
  }),
  play: jest.fn(() => {
    mockStatusListener?.({ playing: true, didJustFinish: false, error: null });
    mockStatusListener?.({ playing: false, didJustFinish: true, error: null });
  }),
  pause: jest.fn(),
  release: jest.fn(),
};

let mockStatusListener: StatusListener | null = null;

describe('GeminiTtsService', () => {
  let fetchSpy: jest.SpyInstance;

  beforeEach(() => {
    mockStatusListener = null;
    mockPlayer.play.mockClear();
    mockPlayer.addListener.mockClear();
    mockPlayer.release.mockClear();
    (createAudioPlayer as jest.Mock).mockReset().mockReturnValue(mockPlayer);
    fetchSpy = jest.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({
        audio_base64: 'd2F2',
        model: 'gemini-3.8-flash-lite-tts',
        voice: 'Kore',
        locale: 'en (requested)',
        duration_ms: 100,
      }), { status: 200 }),
    );
  });

  afterEach(() => fetchSpy.mockRestore());

  it('sends authenticated text to the backend and plays its WAV response', async () => {
    const service = new GeminiTtsService();
    const completed = new Promise<void>((resolve) => {
      service.onState((state) => {
        if (state === 'idle') resolve();
      });
    });

    service.speak(TTS_SAMPLE_TEXT);
    await completed;

    expect(fetchSpy).toHaveBeenCalledWith(
      'https://api.example.test/api/ai/tts',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ Authorization: 'Bearer test-token' }),
        body: JSON.stringify({ text: TTS_SAMPLE_TEXT, language_mode: 'english' }),
      }),
    );
    expect(createAudioPlayer).toHaveBeenCalledWith(
      'data:audio/wav;base64,d2F2',
      expect.objectContaining({ updateInterval: 100 }),
    );
    expect(service.getLastPlaybackMetrics()).toMatchObject({
      provider: 'gemini',
      modelOrVoice: 'gemini-3.8-flash-lite-tts / Kore',
      locale: 'en (requested)',
      latencyMs: expect.any(Number),
      error: null,
    });
    expect(mockPlayer.release).toHaveBeenCalled();
  });

  it('records network errors without switching away from Gemini', async () => {
    fetchSpy.mockRejectedValue(new TypeError('offline'));
    const service = new GeminiTtsService();
    const error = new Promise<string>((resolve) => {
      service.onError(resolve);
    });

    service.speak(TTS_SAMPLE_TEXT);

    await expect(error).resolves.toContain('could not connect');
    expect(service.getLastPlaybackMetrics()).toMatchObject({
      provider: 'gemini',
      error: expect.stringContaining('could not connect'),
      latencyMs: expect.any(Number),
    });
    expect(createAudioPlayer).not.toHaveBeenCalled();
  });

  it('aborts an in-flight backend request when playback is cancelled', async () => {
    let requestSignal: AbortSignal | undefined;
    fetchSpy.mockImplementation((_url, init) => {
      requestSignal = init?.signal ?? undefined;
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          const error = new Error('Request aborted');
          error.name = 'AbortError';
          reject(error);
        }, { once: true });
      });
    });
    const service = new GeminiTtsService();

    service.speak(TTS_SAMPLE_TEXT);
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    await service.stop();

    expect(requestSignal?.aborted).toBe(true);
    expect(service.getLastPlaybackMetrics()?.error).toBe('Playback interrupted.');
  });
});
