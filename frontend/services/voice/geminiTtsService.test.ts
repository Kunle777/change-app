jest.mock('expo-audio', () => ({
  createAudioPlayer: jest.fn(),
  setAudioModeAsync: jest.fn().mockResolvedValue(undefined),
}));
jest.mock('react-native', () => ({ Platform: { OS: 'web' } }));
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
import { Platform } from 'react-native';
import { GeminiTtsService } from './geminiTtsService';
import {
  GEMINI_TTS_PLAYBACK_INTERRUPTED_MESSAGE,
  GEMINI_TTS_RATE_LIMITED_MESSAGE,
  GEMINI_TTS_STREAM_FAILED_MESSAGE,
} from './ttsFailure';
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

function setPlatform(os: 'web' | 'android') {
  Object.defineProperty(Platform, 'OS', { configurable: true, value: os });
}

describe('GeminiTtsService', () => {
  let fetchSpy: jest.SpyInstance;

  beforeEach(() => {
    mockStatusListener = null;
    mockPlayer.play.mockClear();
    mockPlayer.pause.mockClear();
    mockPlayer.play.mockImplementation(() => {
      mockStatusListener?.({ playing: true, didJustFinish: false, error: null });
      mockStatusListener?.({ playing: false, didJustFinish: true, error: null });
    });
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

  afterEach(() => {
    fetchSpy.mockRestore();
    setPlatform('web');
  });

  it('keeps the existing authenticated JSON/WAV path on web', async () => {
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

  it('uses an authenticated remote audio source for native streaming playback', async () => {
    setPlatform('android');
    fetchSpy.mockResolvedValue(new Response(JSON.stringify({
      stream_path: '/api/ai/tts/stream/encrypted-ticket',
      model: 'gemini-3.8-flash-lite-tts',
      voice: 'Kore',
    }), { status: 200 }));
    const service = new GeminiTtsService();
    const completed = new Promise<void>((resolve) => {
      service.onState((state) => {
        if (state === 'idle') resolve();
      });
    });

    service.speak(TTS_SAMPLE_TEXT);
    await completed;

    expect(fetchSpy).toHaveBeenCalledWith(
      'https://api.example.test/api/ai/tts/stream-ticket',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ Authorization: 'Bearer test-token' }),
        body: JSON.stringify({ text: TTS_SAMPLE_TEXT, language_mode: 'english' }),
      }),
    );
    expect(createAudioPlayer).toHaveBeenCalledWith(
      {
        uri: 'https://api.example.test/api/ai/tts/stream/encrypted-ticket',
        headers: expect.objectContaining({ Authorization: 'Bearer test-token' }),
      },
      expect.objectContaining({ updateInterval: 100 }),
    );
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(service.getLastPlaybackMetrics()).toMatchObject({
      provider: 'gemini',
      modelOrVoice: 'gemini-3.8-flash-lite-tts / Kore',
      locale: 'en (requested)',
      error: null,
    });
    expect(mockPlayer.release).toHaveBeenCalled();
  });

  it('reports a native stream playback failure without replaying or falling back', async () => {
    setPlatform('android');
    fetchSpy.mockResolvedValue(new Response(JSON.stringify({
      stream_path: '/api/ai/tts/stream/encrypted-ticket',
      model: 'gemini-3.8-flash-lite-tts',
      voice: 'Kore',
    }), { status: 200 }));
    mockPlayer.play.mockImplementation(() => {
      mockStatusListener?.({ playing: false, didJustFinish: false, error: 'stream failed' });
    });
    const service = new GeminiTtsService();
    const error = new Promise<string>((resolve) => {
      service.onError(resolve);
    });

    service.speak(TTS_SAMPLE_TEXT);

    await expect(error).resolves.toContain('playback failed');
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(createAudioPlayer).toHaveBeenCalledTimes(1);
    expect(mockPlayer.release).toHaveBeenCalled();
  });

  it('releases the native stream player when playback is cancelled', async () => {
    setPlatform('android');
    fetchSpy.mockResolvedValue(new Response(JSON.stringify({
      stream_path: '/api/ai/tts/stream/encrypted-ticket',
      model: 'gemini-3.8-flash-lite-tts',
      voice: 'Kore',
    }), { status: 200 }));
    mockPlayer.play.mockImplementation(() => {
      mockStatusListener?.({ playing: true, didJustFinish: false, error: null });
    });
    const service = new GeminiTtsService();
    const started = new Promise<void>((resolve) => {
      service.onState((state) => {
        if (state === 'speaking') resolve();
      });
    });

    service.speak(TTS_SAMPLE_TEXT);
    await started;
    await service.stop();

    expect(mockPlayer.release).toHaveBeenCalled();
    expect(service.getLastPlaybackMetrics()?.error).toBe('Playback interrupted.');
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  it('reports upstream rate limiting without creating a player or retrying', async () => {
    setPlatform('android');
    fetchSpy.mockResolvedValue(new Response(JSON.stringify({
      detail: 'Gemini voice is temporarily rate-limited. Please try again shortly.',
    }), { status: 429 }));
    const service = new GeminiTtsService();
    const error = new Promise<string>((resolve) => {
      service.onError(resolve);
    });

    service.speak(TTS_SAMPLE_TEXT);

    await expect(error).resolves.toBe(GEMINI_TTS_RATE_LIMITED_MESSAGE);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(createAudioPlayer).not.toHaveBeenCalled();
    expect(service.getLastPlaybackMetrics()?.error).toBe(GEMINI_TTS_RATE_LIMITED_MESSAGE);
  });

  it('distinguishes a stream that never started from an interrupted one', async () => {
    setPlatform('android');
    fetchSpy.mockResolvedValue(new Response(JSON.stringify({
      stream_path: '/api/ai/tts/stream/encrypted-ticket',
      model: 'gemini-3.8-flash-lite-tts',
      voice: 'Kore',
    }), { status: 200 }));
    mockPlayer.play.mockImplementation(() => {
      mockStatusListener?.({ playing: false, didJustFinish: false, error: 'stream failed' });
    });
    const service = new GeminiTtsService();
    const error = new Promise<string>((resolve) => {
      service.onError(resolve);
    });

    service.speak(TTS_SAMPLE_TEXT);

    await expect(error).resolves.toBe(GEMINI_TTS_STREAM_FAILED_MESSAGE);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });

  it('reports mid-playback interruption distinctly', async () => {
    setPlatform('android');
    fetchSpy.mockResolvedValue(new Response(JSON.stringify({
      stream_path: '/api/ai/tts/stream/encrypted-ticket',
      model: 'gemini-3.8-flash-lite-tts',
      voice: 'Kore',
    }), { status: 200 }));
    mockPlayer.play.mockImplementation(() => {
      mockStatusListener?.({ playing: true, didJustFinish: false, error: null });
      mockStatusListener?.({ playing: false, didJustFinish: false, error: 'connection reset' });
    });
    const service = new GeminiTtsService();
    const error = new Promise<string>((resolve) => {
      service.onError(resolve);
    });

    service.speak(TTS_SAMPLE_TEXT);

    await expect(error).resolves.toBe(GEMINI_TTS_PLAYBACK_INTERRUPTED_MESSAGE);
  });

  it('surfaces rate limiting hinted by the native player error', async () => {
    setPlatform('android');
    fetchSpy.mockResolvedValue(new Response(JSON.stringify({
      stream_path: '/api/ai/tts/stream/encrypted-ticket',
      model: 'gemini-3.8-flash-lite-tts',
      voice: 'Kore',
    }), { status: 200 }));
    mockPlayer.play.mockImplementation(() => {
      mockStatusListener?.({ playing: false, didJustFinish: false, error: 'Response code: 429' });
    });
    const service = new GeminiTtsService();
    const error = new Promise<string>((resolve) => {
      service.onError(resolve);
    });

    service.speak(TTS_SAMPLE_TEXT);

    await expect(error).resolves.toBe(GEMINI_TTS_RATE_LIMITED_MESSAGE);
  });

  it('rejects a malformed stream ticket without creating a player', async () => {
    setPlatform('android');
    fetchSpy.mockResolvedValue(new Response(JSON.stringify({
      stream_path: '/api/ai/tts/NotAStreamPath',
      model: 'gemini-3.8-flash-lite-tts',
      voice: 'Kore',
    }), { status: 200 }));
    const service = new GeminiTtsService();
    const error = new Promise<string>((resolve) => {
      service.onError(resolve);
    });

    service.speak(TTS_SAMPLE_TEXT);

    await expect(error).resolves.toContain('invalid audio response');
    expect(createAudioPlayer).not.toHaveBeenCalled();
  });

  it('surfaces ticket-request failures with the server detail', async () => {
    setPlatform('android');
    fetchSpy.mockResolvedValue(new Response(JSON.stringify({
      detail: 'AI processing is off.',
    }), { status: 403 }));
    const service = new GeminiTtsService();
    const error = new Promise<string>((resolve) => {
      service.onError(resolve);
    });

    service.speak(TTS_SAMPLE_TEXT);

    await expect(error).resolves.toContain('AI processing is off.');
    expect(createAudioPlayer).not.toHaveBeenCalled();
    expect(service.getLastPlaybackMetrics()?.error).toContain('AI processing is off.');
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

  it('ignores a superseded utterance that finishes after the next reply starts', async () => {
    type PlayerDouble = {
      listener: StatusListener | null;
      addListener: jest.Mock;
      play: jest.Mock;
      pause: jest.Mock;
      release: jest.Mock;
    };
    const makePlayer = (): PlayerDouble => {
      const double: PlayerDouble = {
        listener: null,
        addListener: jest.fn((_event: string, listener: StatusListener) => {
          double.listener = listener;
          return { remove: jest.fn() };
        }),
        play: jest.fn(),
        pause: jest.fn(),
        release: jest.fn(),
      };
      return double;
    };
    const firstPlayer = makePlayer();
    const secondPlayer = makePlayer();
    // A fetch Response body can only be read once, so each utterance
    // needs its own Response object.
    fetchSpy.mockImplementation(() => Promise.resolve(new Response(JSON.stringify({
      audio_base64: 'd2F2',
      model: 'gemini-3.8-flash-lite-tts',
      voice: 'Kore',
      locale: 'en (requested)',
      duration_ms: 100,
    }), { status: 200 })));
    (createAudioPlayer as jest.Mock)
      .mockReset()
      .mockReturnValueOnce(firstPlayer)
      .mockReturnValue(secondPlayer);
    firstPlayer.play.mockImplementation(() => {
      // The first reply starts playing but never finishes on its own.
      firstPlayer.listener?.({ playing: true, didJustFinish: false, error: null });
    });
    secondPlayer.play.mockImplementation(() => {
      secondPlayer.listener?.({ playing: true, didJustFinish: false, error: null });
      secondPlayer.listener?.({ playing: false, didJustFinish: true, error: null });
    });

    const service = new GeminiTtsService();
    const states: string[] = [];
    service.onState((state) => states.push(state));
    const firstSpeaking = new Promise<void>((resolve) => {
      const off = service.onState((state) => {
        if (state === 'speaking') {
          off();
          resolve();
        }
      });
    });
    const completed = new Promise<void>((resolve) => {
      const off = service.onState((state) => {
        if (state === 'idle') {
          off();
          resolve();
        }
      });
    });

    service.speak('First reply.');
    await firstSpeaking;
    const firstMetrics = service.getLastPlaybackMetrics();

    service.speak('Second reply.');
    await completed;

    const secondMetrics = service.getLastPlaybackMetrics();
    expect(secondMetrics).toMatchObject({
      provider: 'gemini',
      modelOrVoice: 'gemini-3.8-flash-lite-tts / Kore',
      error: null,
    });
    expect(secondMetrics).not.toBe(firstMetrics);
    expect(fetchSpy).toHaveBeenCalledTimes(2);

    // The first reply's player finally reports an error — after being
    // superseded. It must release its own player without touching the
    // second reply's metrics or surfacing a stale failure.
    firstPlayer.listener?.({ playing: false, didJustFinish: false, error: 'connection reset' });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(service.getLastPlaybackMetrics()).toBe(secondMetrics);
    expect(service.getLastPlaybackMetrics()).toMatchObject({ error: null });
    expect(states).not.toContain('error');
    expect(firstPlayer.release).toHaveBeenCalled();
    expect(secondPlayer.release).toHaveBeenCalled();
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
