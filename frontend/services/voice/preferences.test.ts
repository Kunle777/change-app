const store = new Map<string, string>();

jest.mock('@react-native-async-storage/async-storage', () => ({
  getItem: jest.fn(async (key: string) => (store.has(key) ? store.get(key)! : null)),
  setItem: jest.fn(async (key: string, value: string) => {
    store.set(key, value);
  }),
}));

import AsyncStorage from '@react-native-async-storage/async-storage';
import {
  getAutoSpeak,
  getLastTtsTiming,
  saveLastTtsTiming,
  setAutoSpeak,
} from '../preferences';
import type { AutoSpeakTimingReport } from './types';

describe('auto-speak preference default', () => {
  beforeEach(() => {
    store.clear();
    jest.clearAllMocks();
  });

  it('resolves a missing preference to enabled', async () => {
    await expect(getAutoSpeak()).resolves.toBe(true);
  });

  it('keeps a stored true enabled', async () => {
    await setAutoSpeak(true);
    await expect(getAutoSpeak()).resolves.toBe(true);
  });

  it('honors a stored false', async () => {
    await setAutoSpeak(false);
    await expect(getAutoSpeak()).resolves.toBe(false);
  });

  it('persists toggling off and back on', async () => {
    await setAutoSpeak(false);
    await expect(getAutoSpeak()).resolves.toBe(false);
    await setAutoSpeak(true);
    await expect(getAutoSpeak()).resolves.toBe(true);
  });

  it('never writes while reading, so an explicit opt-out cannot be silently re-enabled', async () => {
    await setAutoSpeak(false);
    jest.clearAllMocks();
    await getAutoSpeak();
    await getAutoSpeak();
    expect(AsyncStorage.setItem).not.toHaveBeenCalled();
    await expect(getAutoSpeak()).resolves.toBe(false);
  });

  it('resolves an unreadable value to the enabled default', async () => {
    store.set('settings_auto_speak', 'not-json{{{');
    await expect(getAutoSpeak()).resolves.toBe(true);
  });
});

describe('last TTS timing persistence', () => {
  const report: AutoSpeakTimingReport = {
    messageId: 'm1',
    recordedAt: '2026-12-12T00:00:00.000Z',
    provider: 'gemini',
    chunkCount: 1,
    fullTextLength: 500,
    spokenTextLength: 400,
    conciseApplied: true,
    chatCompleteAt: 1000,
    triggerAt: 1010,
    requestStartAt: 1020,
    responseReceivedAt: 1200,
    playbackStartAt: 1300,
    triggerDelayMs: 10,
    requestMs: 180,
    prepareMs: 100,
    totalToPlaybackSignalMs: 300,
    errorStage: null,
    errorName: null,
  };

  beforeEach(() => {
    store.clear();
    jest.clearAllMocks();
  });

  it('returns null when no timing was recorded', async () => {
    await expect(getLastTtsTiming()).resolves.toBeNull();
  });

  it('round-trips a timing report without message text', async () => {
    await saveLastTtsTiming(report);
    await expect(getLastTtsTiming()).resolves.toEqual(report);
    expect(store.get('settings_tts_last_timing')).not.toContain('Hello');
  });

  it('returns null for an unreadable stored value', async () => {
    store.set('settings_tts_last_timing', 'not-json{{{');
    await expect(getLastTtsTiming()).resolves.toBeNull();
  });
});
