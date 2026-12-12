import { createAudioPlayer, setAudioModeAsync } from 'expo-audio';

import { API_BASE_URL } from '../api';
import { getAuthHeader } from '../supabase';
import { getSpokenLanguage } from '../preferences';
import { chunkSpeakableText } from './ttsText';
import type {
  SpokenLanguageMode,
  TextToSpeechService,
  TtsCapabilities,
  TtsPlaybackMetrics,
  TtsPlaybackState,
  TtsProvider,
  Unsubscribe,
} from './types';
import {
  noteTtsPlaybackStart,
  noteTtsRequestStart,
  noteTtsResponseReceived,
  noteTtsTimingError,
} from './ttsLatency';
import { diagnosticErrorName, voiceDiagnostic } from './voiceDiagnostics';

const REQUEST_TIMEOUT_MS = 40000;
const PLAYBACK_START_TIMEOUT_MS = 10000;
const MAX_TTS_CHUNK_LENGTH = 3500;

type GeminiAudioResponse = {
  audio_base64: string;
  model: string;
  voice: string;
  locale: string;
  duration_ms: number;
};

function isGeminiAudioResponse(value: unknown): value is GeminiAudioResponse {
  if (typeof value !== 'object' || value === null) return false;
  const response = value as Record<string, unknown>;
  return typeof response.audio_base64 === 'string'
    && typeof response.model === 'string'
    && typeof response.voice === 'string'
    && typeof response.locale === 'string'
    && typeof response.duration_ms === 'number';
}

export class GeminiTtsService implements TextToSpeechService {
  readonly providerName = 'gemini-tts';

  private stateListeners = new Set<(state: TtsPlaybackState) => void>();
  private errorListeners = new Set<(message: string) => void>();
  private sequence = 0;
  private abortRequest: AbortController | null = null;
  private cancelPlayback: (() => void) | null = null;
  private player: ReturnType<typeof createAudioPlayer> | null = null;
  private metrics: TtsPlaybackMetrics | null = null;
  private inProgress = false;
  private playedDurationMs = 0;

  speak(text: string, provider?: TtsProvider): void {
    void provider;
    const chunks = chunkSpeakableText(text, MAX_TTS_CHUNK_LENGTH);
    if (chunks.length === 0) return;
    noteTtsRequestStart('gemini', chunks.length);
    const sequence = ++this.sequence;
    voiceDiagnostic('tts.gemini.speak.begin', {
      chunkCount: chunks.length,
      textLength: text.length,
    });
    this.inProgress = true;
    this.playedDurationMs = 0;
    this.metrics = {
      provider: 'gemini',
      modelOrVoice: 'Gemini TTS',
      locale: 'pending',
      latencyMs: null,
      audioDurationMs: null,
      error: null,
    };
    void getSpokenLanguage().then((mode) => {
      voiceDiagnostic('tts.gemini.language.ready', { mode });
      return this.generateAndPlay(chunks, mode, sequence);
    })
      .catch((error: unknown) => {
        if (sequence !== this.sequence) return;
        noteTtsTimingError(error);
        voiceDiagnostic('tts.gemini.speak.error', {
          errorName: diagnosticErrorName(error),
        });
        this.fail(
          error instanceof Error ? error.message : 'Gemini TTS could not play this reply.',
        );
      });
  }

  private async generateAndPlay(
    chunks: string[],
    mode: SpokenLanguageMode,
    sequence: number,
  ): Promise<void> {
    let totalLatencyMs = 0;
    let totalDurationMs = 0;
    let modelOrVoice = 'Gemini TTS';
    let locale = 'model-selected';

    for (const [chunkIndex, text] of chunks.entries()) {
      if (sequence !== this.sequence) return;
      voiceDiagnostic('tts.gemini.request.begin', {
        chunkIndex: chunkIndex + 1,
        chunkCount: chunks.length,
        languageMode: mode,
      });
      const requestStartedAt = Date.now();
      const controller = new AbortController();
      this.abortRequest = controller;
      let timedOut = false;
      const timeout = setTimeout(() => {
        timedOut = true;
        controller.abort();
      }, REQUEST_TIMEOUT_MS);

      let response: Response;
      let responseBody: unknown;
      try {
        const headers = await getAuthHeader();
        response = await fetch(`${API_BASE_URL}/api/ai/tts`, {
          method: 'POST',
          headers,
          signal: controller.signal,
          body: JSON.stringify({ text, language_mode: mode }),
        });
        const responseText = await response.text();
        try {
          responseBody = JSON.parse(responseText);
        } catch {
          responseBody = {};
        }
      } catch (error) {
        clearTimeout(timeout);
        if (sequence !== this.sequence) return;
        totalLatencyMs += Date.now() - requestStartedAt;
        if (this.metrics) {
          this.metrics = { ...this.metrics, latencyMs: totalLatencyMs };
        }
        if (timedOut) {
          voiceDiagnostic('tts.gemini.request.timeout', {
            elapsedMs: Date.now() - requestStartedAt,
          });
          throw new Error('Gemini TTS timed out. Try Device Voice instead.');
        }
        if (error instanceof Error && error.name === 'AbortError') {
          voiceDiagnostic('tts.gemini.request.aborted');
          return;
        }
        voiceDiagnostic('tts.gemini.request.network_error', {
          errorName: diagnosticErrorName(error),
          elapsedMs: Date.now() - requestStartedAt,
        });
        throw new Error('Gemini TTS could not connect. Check your connection or switch to Device Voice.');
      } finally {
        clearTimeout(timeout);
        if (this.abortRequest === controller) this.abortRequest = null;
      }

      if (sequence !== this.sequence) return;
      totalLatencyMs += Date.now() - requestStartedAt;
      if (this.metrics) {
        this.metrics = { ...this.metrics, latencyMs: totalLatencyMs };
      }
      voiceDiagnostic('tts.gemini.response.received', {
        status: response.status,
        elapsedMs: Date.now() - requestStartedAt,
      });
      if (chunkIndex === 0) noteTtsResponseReceived();
      if (!response.ok) {
        const detail = typeof responseBody === 'object' && responseBody !== null
          ? (responseBody as Record<string, unknown>).detail
          : null;
        voiceDiagnostic('tts.gemini.response.error', {
          status: response.status,
          detailLength: typeof detail === 'string' ? detail.length : 0,
        });
        throw new Error(
          typeof detail === 'string'
            ? detail
            : 'Gemini TTS could not generate audio. Try Device Voice instead.',
        );
      }

      if (!isGeminiAudioResponse(responseBody)) {
        voiceDiagnostic('tts.gemini.response.invalid');
        throw new Error('Gemini TTS returned an invalid audio response. Try Device Voice instead.');
      }

      totalDurationMs += responseBody.duration_ms;
      modelOrVoice = `${responseBody.model} / ${responseBody.voice}`;
      locale = responseBody.locale;
      voiceDiagnostic('tts.gemini.audio.received', {
        model: responseBody.model,
        voice: responseBody.voice,
        locale,
        format: 'wav',
        durationMs: responseBody.duration_ms,
        base64Length: responseBody.audio_base64.length,
      });
      this.metrics = {
        provider: 'gemini',
        modelOrVoice,
        locale,
        latencyMs: totalLatencyMs,
        audioDurationMs: totalDurationMs,
        error: null,
      };

      await setAudioModeAsync({
        playsInSilentMode: true,
        interruptionMode: 'doNotMix',
      });
      if (sequence !== this.sequence) return;
      await this.playAudio(responseBody.audio_base64, sequence, totalDurationMs);
    }

    if (sequence === this.sequence) {
      this.inProgress = false;
      this.emitState('idle');
    }
  }

  private playAudio(
    audioBase64: string,
    sequence: number,
    expectedDurationMs: number,
  ): Promise<void> {
    return new Promise((resolve, reject) => {
      const player = createAudioPlayer(`data:audio/wav;base64,${audioBase64}`, {
        updateInterval: 100,
      });
      voiceDiagnostic('tts.gemini.player.created');
      this.player = player;
      let startedAt: number | null = null;
      let settled = false;
      const startTimeout = setTimeout(() => {
        voiceDiagnostic('tts.gemini.player.start_timeout', {
          timeoutMs: PLAYBACK_START_TIMEOUT_MS,
        });
        finish(new Error('Gemini audio could not start playing. Try Device Voice instead.'));
      }, PLAYBACK_START_TIMEOUT_MS);
      const subscription = player.addListener('playbackStatusUpdate', (status) => {
        if (settled || sequence !== this.sequence) {
          finish();
          return;
        }
        if (status.error) {
          voiceDiagnostic('tts.gemini.player.error', {
            errorLength: status.error.length,
          });
          finish(new Error('Gemini audio playback failed. Try Device Voice instead.'));
          return;
        }
        if (status.playing && startedAt === null) {
          startedAt = Date.now();
          clearTimeout(startTimeout);
          noteTtsPlaybackStart();
          voiceDiagnostic('tts.gemini.player.started');
          this.emitState('speaking');
        }
        if (status.didJustFinish) finish();
      });

      const finish = (error?: Error) => {
        if (settled) return;
        settled = true;
        voiceDiagnostic('tts.gemini.player.finish', {
          started: startedAt !== null,
          interrupted: Boolean(error),
          errorName: error ? diagnosticErrorName(error) : 'none',
        });
        clearTimeout(startTimeout);
        subscription.remove();
        if (this.player === player) this.player = null;
        player.release();
        if (this.cancelPlayback === cancel) this.cancelPlayback = null;
        if (startedAt !== null) {
          const playedMs = Date.now() - startedAt;
          this.playedDurationMs += Math.min(playedMs, expectedDurationMs);
          voiceDiagnostic('tts.gemini.player.finished', {
            playedMs: Math.min(playedMs, expectedDurationMs),
            expectedDurationMs,
            interrupted: Boolean(error),
          });
        }
        if (this.metrics) {
          this.metrics = {
            ...this.metrics,
            audioDurationMs: this.playedDurationMs,
          };
        }
        if (error) reject(error);
        else resolve();
      };
      const cancel = () => finish();
      this.cancelPlayback = cancel;
      player.play();
    });
  }

  async stop(): Promise<void> {
    voiceDiagnostic('tts.gemini.stop.request', {
      requestActive: this.abortRequest !== null,
      playerActive: this.player !== null,
    });
    this.sequence++;
    this.abortRequest?.abort();
    this.abortRequest = null;
    this.cancelPlayback?.();
    this.cancelPlayback = null;
    this.player?.pause();
    this.player?.release();
    this.player = null;
    if (this.inProgress && this.metrics) {
      this.metrics = {
        ...this.metrics,
        audioDurationMs: this.playedDurationMs,
        error: 'Playback interrupted.',
      };
    }
    this.inProgress = false;
    this.emitState('idle');
  }

  async isSpeaking(): Promise<boolean> {
    return this.player?.playing ?? false;
  }

  async getCapabilities(): Promise<TtsCapabilities> {
    return {
      languages: ['en'],
      hasEnglishVoice: true,
      hasPidginVoice: false,
      pauseResume: false,
      processing: 'network',
    };
  }

  getLastPlaybackMetrics(): TtsPlaybackMetrics | null {
    return this.metrics;
  }

  onState(listener: (state: TtsPlaybackState) => void): Unsubscribe {
    this.stateListeners.add(listener);
    return () => this.stateListeners.delete(listener);
  }

  onError(listener: (message: string) => void): Unsubscribe {
    this.errorListeners.add(listener);
    return () => this.errorListeners.delete(listener);
  }

  private fail(message: string): void {
    this.inProgress = false;
    if (this.metrics) this.metrics = { ...this.metrics, error: message };
    this.errorListeners.forEach((listener) => listener(message));
    this.emitState('error');
  }

  private emitState(state: TtsPlaybackState): void {
    this.stateListeners.forEach((listener) => listener(state));
  }
}
