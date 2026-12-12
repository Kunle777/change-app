jest.mock('../preferences', () => ({
  saveLastTtsTiming: jest.fn().mockResolvedValue(undefined),
}));

import { saveLastTtsTiming } from '../preferences';
import {
  beginAutoSpeakTiming,
  cancelAutoSpeakTiming,
  formatAutoSpeakTiming,
  getLastAutoSpeakTiming,
  noteTtsPlaybackStart,
  noteTtsRequestStart,
  noteTtsResponseReceived,
  noteTtsTimingError,
} from './ttsLatency';

const saveMock = saveLastTtsTiming as jest.Mock;

describe('auto-speak timing', () => {
  let now: jest.SpyInstance;

  beforeEach(() => {
    saveMock.mockClear();
    now = jest.spyOn(Date, 'now');
  });

  afterEach(() => {
    now.mockRestore();
  });

  function begin(messageId = 'm1', chatCompleteAt = 1000) {
    now.mockReturnValueOnce(1010);
    beginAutoSpeakTiming({
      messageId,
      chatCompleteAt,
      fullTextLength: 500,
      spokenTextLength: 400,
      conciseApplied: true,
    });
  }

  it('ignores stage notes when no run is active', () => {
    cancelAutoSpeakTiming();
    noteTtsRequestStart('gemini', 1);
    noteTtsResponseReceived();
    noteTtsPlaybackStart();
    noteTtsTimingError(new Error('boom'));
    expect(getLastAutoSpeakTiming()).toBeNull();
    expect(saveMock).not.toHaveBeenCalled();
  });

  it('records measured gemini stage durations and persists the report', () => {
    begin('gemini-1');
    now.mockReturnValueOnce(1020);
    noteTtsRequestStart('gemini', 2);
    now.mockReturnValueOnce(1200);
    noteTtsResponseReceived();
    now.mockReturnValueOnce(1300);
    noteTtsPlaybackStart();

    const report = getLastAutoSpeakTiming();
    expect(report).toMatchObject({
      messageId: 'gemini-1',
      provider: 'gemini',
      chunkCount: 2,
      fullTextLength: 500,
      spokenTextLength: 400,
      conciseApplied: true,
      triggerDelayMs: 10,
      requestMs: 180,
      prepareMs: 100,
      totalToPlaybackSignalMs: 300,
      errorStage: null,
      errorName: null,
    });
    expect(saveMock).toHaveBeenCalledTimes(1);
    expect(saveMock).toHaveBeenCalledWith(report);
  });

  it('leaves requestMs null for on-device voices and measures prepare from request start', () => {
    begin('device-1');
    now.mockReturnValueOnce(1050);
    noteTtsRequestStart('device', null);
    now.mockReturnValueOnce(1100);
    noteTtsPlaybackStart();

    const report = getLastAutoSpeakTiming();
    expect(report).toMatchObject({
      provider: 'device',
      chunkCount: null,
      requestMs: null,
      prepareMs: 50,
      totalToPlaybackSignalMs: 100,
    });
  });

  it('records only the error name and stage on failure', () => {
    begin('fail-1');
    now.mockReturnValueOnce(1020);
    noteTtsRequestStart('gemini', 1);
    noteTtsTimingError(new TypeError('Load failed: secret text'));

    const report = getLastAutoSpeakTiming();
    expect(report?.errorStage).toBe('request');
    expect(report?.errorName).toBe('TypeError');
    expect(report?.totalToPlaybackSignalMs).toBeNull();
    expect(JSON.stringify(report)).not.toContain('secret text');
    expect(saveMock).toHaveBeenCalledTimes(1);
  });

  it('ignores late notes after a run settles', () => {
    begin('settled-1');
    now.mockReturnValueOnce(1020);
    noteTtsRequestStart('gemini', 1);
    now.mockReturnValueOnce(1200);
    noteTtsResponseReceived();
    now.mockReturnValueOnce(1300);
    noteTtsPlaybackStart();
    const first = getLastAutoSpeakTiming();

    now.mockReturnValueOnce(9000);
    noteTtsRequestStart('device', 9);
    noteTtsPlaybackStart();

    expect(getLastAutoSpeakTiming()).toBe(first);
    expect(saveMock).toHaveBeenCalledTimes(1);
  });

  it('supersedes an unsettled run when a new utterance begins', () => {
    begin('old-1');
    begin('new-2');
    now.mockReturnValueOnce(1020);
    noteTtsRequestStart('gemini', 1);
    now.mockReturnValueOnce(1200);
    noteTtsResponseReceived();
    now.mockReturnValueOnce(1300);
    noteTtsPlaybackStart();

    expect(getLastAutoSpeakTiming()?.messageId).toBe('new-2');
  });

  it('cancel drops an unsettled run without persisting', () => {
    begin('cancelled-1');
    cancelAutoSpeakTiming();
    noteTtsPlaybackStart();
    expect(saveMock).not.toHaveBeenCalled();
  });
});

describe('formatAutoSpeakTiming', () => {
  it('reports no timing when none was recorded', () => {
    expect(formatAutoSpeakTiming(null)).toBe('No auto-speak timing recorded yet.');
  });

  it('summarizes durations and marks the audible caveat explicitly', () => {
    cancelAutoSpeakTiming();
    const nowSpy = jest.spyOn(Date, 'now');
    nowSpy.mockReturnValueOnce(1010);
    beginAutoSpeakTiming({
      messageId: 'fmt-1',
      chatCompleteAt: 1000,
      fullTextLength: 500,
      spokenTextLength: 400,
      conciseApplied: true,
    });
    nowSpy.mockReturnValueOnce(1020);
    noteTtsRequestStart('gemini', 1);
    nowSpy.mockReturnValueOnce(1200);
    noteTtsResponseReceived();
    nowSpy.mockReturnValueOnce(1300);
    noteTtsPlaybackStart();
    nowSpy.mockRestore();

    const summary = formatAutoSpeakTiming(getLastAutoSpeakTiming());
    expect(summary).toContain('Gemini');
    expect(summary).toContain('Completed');
    expect(summary).toContain('concise 400/500 chars');
    expect(summary).toContain('trigger 10 ms');
    expect(summary).toContain('request 180 ms');
    expect(summary).toContain('prepare 100 ms');
    expect(summary).toContain('total 300 ms');
    expect(summary).toContain('measured to player-start signal; audible sound follows');
  });

  it('shows failures without message content', () => {
    cancelAutoSpeakTiming();
    const nowSpy = jest.spyOn(Date, 'now');
    nowSpy.mockReturnValueOnce(1010);
    beginAutoSpeakTiming({
      messageId: 'fmt-err',
      chatCompleteAt: 1000,
      fullTextLength: 60,
      spokenTextLength: 60,
      conciseApplied: false,
    });
    nowSpy.mockReturnValueOnce(1020);
    noteTtsRequestStart('gemini', 1);
    noteTtsTimingError(new Error('contains private reply words'));
    nowSpy.mockRestore();

    const summary = formatAutoSpeakTiming(getLastAutoSpeakTiming());
    expect(summary).toContain('Error (request, Error)');
    expect(summary).toContain('full 60 chars');
    expect(summary).not.toContain('private reply words');
  });
});
