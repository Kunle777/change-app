import { saveLastTtsTiming } from '../preferences';
import type { AutoSpeakTimingReport, TtsProvider, TtsTimingStage } from './types';
import { diagnosticErrorName, voiceDiagnostic } from './voiceDiagnostics';

/** Shown wherever a timing is displayed, so measured vs estimate is explicit. */
export const TIMING_AUDIBLE_NOTE = 'measured to player-start signal; audible sound follows';

type ActiveRun = {
  messageId: string;
  chatCompleteAt: number;
  triggerAt: number;
  fullTextLength: number;
  spokenTextLength: number;
  conciseApplied: boolean;
  provider: TtsProvider | null;
  chunkCount: number | null;
  requestStartAt: number | null;
  responseReceivedAt: number | null;
  playbackStartAt: number | null;
  settled: boolean;
};

let active: ActiveRun | null = null;
let lastReport: AutoSpeakTimingReport | null = null;

/**
 * Starts timing one auto-speak utterance. The single-speech controller
 * guarantees at most one utterance is in flight, so a new run safely
 * supersedes any unsettled previous run.
 */
export function beginAutoSpeakTiming(input: {
  messageId: string;
  chatCompleteAt: number;
  fullTextLength: number;
  spokenTextLength: number;
  conciseApplied: boolean;
}): void {
  const triggerAt = Date.now();
  active = { ...input, triggerAt, provider: null, chunkCount: null, requestStartAt: null, responseReceivedAt: null, playbackStartAt: null, settled: false };
  voiceDiagnostic('tts.timing.begin', {
    triggerDelayMs: triggerAt - input.chatCompleteAt,
    fullLength: input.fullTextLength,
    spokenLength: input.spokenTextLength,
    concise: input.conciseApplied,
  });
}

/** Drops an unsettled run (utterance stopped before playback started). */
export function cancelAutoSpeakTiming(): void {
  active = null;
}

export function noteTtsRequestStart(provider: TtsProvider, chunkCount: number | null): void {
  const run = active;
  if (!run || run.settled || run.requestStartAt !== null) return;
  run.provider = provider;
  run.chunkCount = chunkCount;
  run.requestStartAt = Date.now();
  voiceDiagnostic('tts.timing.request_start', {
    provider,
    chunkCount,
    elapsedSinceTriggerMs: run.requestStartAt - run.triggerAt,
  });
}

export function noteTtsResponseReceived(): void {
  const run = active;
  if (!run || run.settled || run.requestStartAt === null || run.responseReceivedAt !== null) return;
  run.responseReceivedAt = Date.now();
  voiceDiagnostic('tts.timing.response_received', {
    provider: run.provider,
    requestMs: run.responseReceivedAt - run.requestStartAt,
  });
}

export function noteTtsPlaybackStart(): void {
  const run = active;
  if (!run || run.settled) return;
  run.playbackStartAt = Date.now();
  finalize(null);
}

export function noteTtsTimingError(error: unknown): void {
  const run = active;
  if (!run || run.settled) return;
  const stage: TtsTimingStage = run.playbackStartAt !== null || run.responseReceivedAt !== null
    ? 'playback'
    : run.requestStartAt !== null ? 'request' : 'trigger';
  finalize({ stage, errorName: diagnosticErrorName(error) });
}

function finalize(error: { stage: TtsTimingStage; errorName: string } | null): void {
  const run = active;
  if (!run || run.settled) return;
  run.settled = true;
  const anchor = run.responseReceivedAt ?? run.requestStartAt;
  const report: AutoSpeakTimingReport = {
    messageId: run.messageId,
    recordedAt: new Date().toISOString(),
    provider: run.provider,
    chunkCount: run.chunkCount,
    fullTextLength: run.fullTextLength,
    spokenTextLength: run.spokenTextLength,
    conciseApplied: run.conciseApplied,
    chatCompleteAt: run.chatCompleteAt,
    triggerAt: run.triggerAt,
    requestStartAt: run.requestStartAt,
    responseReceivedAt: run.responseReceivedAt,
    playbackStartAt: run.playbackStartAt,
    triggerDelayMs: run.triggerAt - run.chatCompleteAt,
    requestMs: run.requestStartAt !== null && run.responseReceivedAt !== null
      ? run.responseReceivedAt - run.requestStartAt
      : null,
    prepareMs: anchor !== null && run.playbackStartAt !== null
      ? run.playbackStartAt - anchor
      : null,
    totalToPlaybackSignalMs: run.playbackStartAt !== null
      ? run.playbackStartAt - run.chatCompleteAt
      : null,
    errorStage: error?.stage ?? null,
    errorName: error?.errorName ?? null,
  };
  lastReport = report;
  voiceDiagnostic('tts.timing.complete', {
    provider: report.provider,
    triggerDelayMs: report.triggerDelayMs,
    requestMs: report.requestMs,
    prepareMs: report.prepareMs,
    totalToPlaybackSignalMs: report.totalToPlaybackSignalMs,
    concise: report.conciseApplied,
    errorStage: report.errorStage,
    errorName: report.errorName,
  });
  void saveLastTtsTiming(report).catch(() => {});
}

export function getLastAutoSpeakTiming(): AutoSpeakTimingReport | null {
  return lastReport;
}

function formatMs(value: number | null): string {
  return value === null ? 'n/a' : `${value} ms`;
}

/** One-line durations-only summary for the Voice settings screen. */
export function formatAutoSpeakTiming(report: AutoSpeakTimingReport | null): string {
  if (!report) return 'No auto-speak timing recorded yet.';
  const provider = report.provider === 'gemini' ? 'Gemini' : report.provider === 'device' ? 'Device' : 'Unknown';
  const status = report.errorName ? `Error (${report.errorStage}, ${report.errorName})` : 'Completed';
  const concise = report.conciseApplied
    ? `concise ${report.spokenTextLength}/${report.fullTextLength} chars`
    : `full ${report.fullTextLength} chars`;
  return `${provider} | ${status} | ${concise} | trigger ${formatMs(report.triggerDelayMs)} | request ${formatMs(report.requestMs)} | prepare ${formatMs(report.prepareMs)} | total ${formatMs(report.totalToPlaybackSignalMs)} (${TIMING_AUDIBLE_NOTE})`;
}
