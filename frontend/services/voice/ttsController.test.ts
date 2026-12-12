jest.mock('../preferences', () => ({
  saveLastTtsTiming: jest.fn().mockResolvedValue(undefined),
}));

import { TtsController } from './ttsController';
import { getLastAutoSpeakTiming, noteTtsPlaybackStart } from './ttsLatency';
import type {
  TextToSpeechService,
  TtsCapabilities,
  TtsPlaybackState,
} from './types';

class FakeTtsService implements TextToSpeechService {
  readonly providerName = 'fake';
  readonly calls: string[] = [];
  spoken: string[] = [];
  private stateListeners = new Set<(state: TtsPlaybackState) => void>();
  private errorListeners = new Set<(message: string) => void>();

  speak(text: string): void {
    this.calls.push('speak');
    this.spoken.push(text);
  }

  async stop(): Promise<void> {
    this.calls.push('stop');
  }

  async isSpeaking(): Promise<boolean> {
    return false;
  }

  async getCapabilities(): Promise<TtsCapabilities> {
    return {
      languages: ['en-US'],
      hasEnglishVoice: true,
      hasPidginVoice: false,
      pauseResume: false,
      processing: 'on-device',
    };
  }

  getLastPlaybackMetrics(): null {
    return null;
  }

  onState(listener: (state: TtsPlaybackState) => void): () => void {
    this.stateListeners.add(listener);
    return () => {
      this.stateListeners.delete(listener);
    };
  }

  onError(listener: (message: string) => void): () => void {
    this.errorListeners.add(listener);
    return () => {
      this.errorListeners.delete(listener);
    };
  }

  emitState(state: TtsPlaybackState): void {
    this.stateListeners.forEach((listener) => listener(state));
  }

  emitError(message: string): void {
    this.errorListeners.forEach((listener) => listener(message));
  }

  get listenerCount(): number {
    return this.stateListeners.size + this.errorListeners.size;
  }
}

describe('TtsController', () => {
  it('starts idle with no active message', () => {
    const controller = new TtsController(new FakeTtsService());
    expect(controller.getSnapshot()).toEqual({ status: 'idle', activeId: null, error: null });
    controller.dispose();
  });

  it('reports empty and touches nothing when no words survive cleanup', async () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);
    await expect(controller.speakMessage('m1', '   ')).resolves.toBe('empty');
    expect(service.calls).toEqual([]);
    expect(controller.getSnapshot().status).toBe('idle');
    controller.dispose();
  });

  it('stops before every speak and walks loading to speaking to idle', async () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);
    const seen: string[] = [];
    controller.onChange((snapshot) => seen.push(snapshot.status));

    await expect(controller.speakMessage('m1', 'Hello **there**.')).resolves.toBe('started');
    expect(service.calls).toEqual(['stop', 'speak']);
    expect(service.spoken).toEqual(['Hello there.']);
    expect(controller.getSnapshot()).toEqual({ status: 'loading', activeId: 'm1', error: null });

    service.emitState('speaking');
    expect(controller.getSnapshot().status).toBe('speaking');

    service.emitState('idle');
    expect(controller.getSnapshot()).toEqual({ status: 'idle', activeId: null, error: null });
    expect(seen).toEqual(['loading', 'speaking', 'idle']);
    controller.dispose();
  });

  it('never overlaps: a second message stops the first', async () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);

    await controller.speakMessage('m1', 'First message.');
    service.emitState('speaking');
    await controller.speakMessage('m2', 'Second message.');

    expect(service.calls).toEqual(['stop', 'speak', 'stop', 'speak']);
    expect(controller.getSnapshot().activeId).toBe('m2');
    controller.dispose();
  });

  it('surfaces playback failures with the provider message', async () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);
    const failures: Array<[string, string | null]> = [];
    controller.onFailure((message, activeId) => failures.push([message, activeId]));

    await controller.speakMessage('m1', 'Hello.');
    service.emitError('Engine missing.');
    service.emitState('error');

    expect(controller.getSnapshot()).toEqual({ status: 'error', activeId: null, error: 'Engine missing.' });
    expect(failures).toEqual([['Engine missing.', 'm1']]);
    controller.dispose();
  });

  it('stop clears an error back to idle', async () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);

    await controller.speakMessage('m1', 'Hello.');
    service.emitError('Engine missing.');
    service.emitState('error');
    await controller.stop();

    expect(controller.getSnapshot()).toEqual({ status: 'idle', activeId: null, error: null });
    controller.dispose();
  });

  it('dispose detaches from the service', () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);
    expect(service.listenerCount).toBe(2);
    controller.dispose();
    expect(service.listenerCount).toBe(0);
  });

  it('quiets other voice sessions before speaking, never for empty text', async () => {
    const service = new FakeTtsService();
    const order: string[] = [];
    const controller = new TtsController(service, async () => {
      order.push('quiet');
    });
    const stop = service.stop.bind(service);
    service.stop = async () => {
      order.push('stop');
      await stop();
    };

    await controller.speakMessage('m1', 'Hello.');
    expect(order).toEqual(['quiet', 'stop']);

    order.length = 0;
    await controller.speakMessage('m2', '   ');
    expect(order).toEqual([]);
    controller.dispose();
  });

  it('exposes provider capabilities', async () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);
    await expect(controller.getCapabilities()).resolves.toMatchObject({
      hasEnglishVoice: true,
      hasPidginVoice: false,
    });
    controller.dispose();
  });

  it('speaks the full text by default, even for long replies with filler', async () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);
    const reply = [
      'Hello there, welcome back to your evening check-in session with your personal coach.',
      'You completed three tasks today, which is genuinely solid progress overall for tonight, and that momentum matters.',
      'Your portfolio task is due tomorrow at 4 PM sharp in the Lagos timezone, so plan ahead.',
      'Your morning routine streak just reached seven days, which deserves real recognition and quiet pride.',
      'Let me know if you would like me to adjust anything else about your plan tonight at all.',
    ].join(' ');

    await expect(controller.speakMessage('m1', reply)).resolves.toBe('started');
    expect(service.spoken).toEqual([reply]);
    controller.dispose();
  });

  it('conciseSpoken shortens only the string handed to the service', async () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);
    const reply = [
      'Hello there, welcome back to your evening check-in session with your personal coach.',
      'You completed three tasks today, which is genuinely solid progress overall for tonight, and that momentum matters.',
      'Your portfolio task is due tomorrow at 4 PM sharp in the Lagos timezone, so plan ahead.',
      'Your morning routine streak just reached seven days, which deserves real recognition and quiet pride.',
      'Let me know if you would like me to adjust anything else about your plan tonight at all.',
    ].join(' ');

    await expect(
      controller.speakMessage('m1', reply, undefined, { conciseSpoken: true }),
    ).resolves.toBe('started');
    expect(service.spoken).toHaveLength(1);
    expect(service.spoken[0]).not.toContain('Hello there');
    expect(service.spoken[0]).not.toContain('Let me know');
    expect(service.spoken[0]).toContain('4 PM');
    // The caller's written reply is untouched.
    expect(reply).toContain('Hello there');
    expect(reply).toContain('Let me know');
    controller.dispose();
  });

  it('chatCompleteAt starts a latency run settled by playback', async () => {
    const service = new FakeTtsService();
    const controller = new TtsController(service);
    const chatCompleteAt = Date.now() - 25;

    await controller.speakMessage('timed-1', 'Hello there, friend.', undefined, { chatCompleteAt });
    expect(getLastAutoSpeakTiming()).toBeNull();
    noteTtsPlaybackStart();
    const report = getLastAutoSpeakTiming();
    expect(report?.messageId).toBe('timed-1');
    expect(report?.triggerDelayMs).toBeGreaterThanOrEqual(0);
    expect(report?.conciseApplied).toBe(false);
    controller.dispose();
  });
});
