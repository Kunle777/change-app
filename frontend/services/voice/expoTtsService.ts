import { Platform } from 'react-native';
import * as Speech from 'expo-speech';
import type { Voice } from 'expo-speech';

import { getSpokenLanguage } from '../preferences';
import { TTS_PITCH, TTS_RATE, pickCoachVoice } from './coachVoice';
import { ttsLanguagesFor } from './languages';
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
import { noteTtsPlaybackStart, noteTtsRequestStart, noteTtsTimingError } from './ttsLatency';
import { voiceDiagnostic } from './voiceDiagnostics';

/**
 * On-device text-to-speech via the official Expo module (platform TTS
 * voices). No audio is stored or uploaded; speech runs through the OS
 * speech service. expo-speech queues utterances, so callers must stop
 * before speaking — the TtsController guarantees that.
 */
export class ExpoTtsService implements TextToSpeechService {
  readonly providerName = 'expo-speech';

  private stateListeners = new Set<(state: TtsPlaybackState) => void>();
  private errorListeners = new Set<(message: string) => void>();
  private voices: Voice[] = [];
  private voiceLookup: Promise<void> | null = null;
  private voiceByMode = new Map<SpokenLanguageMode, string | undefined>();
  private utterance = 0;
  private metrics: TtsPlaybackMetrics | null = null;
  private requestedAt = 0;
  private chunkStartedAt: number | null = null;
  private elapsedMs = 0;
  private inProgress = false;

  speak(text: string, provider?: TtsProvider): void {
    void provider;
    const clean = text.trim();
    if (!clean) return;
    // Chunking happens after the async voice lookup; the count stays unknown.
    noteTtsRequestStart('device', null);
    if (!this.voiceLookup) {
      this.voiceLookup = Speech.getAvailableVoicesAsync().then(
        (voices) => {
          this.voices = voices;
        },
        () => {
          this.voices = [];
        },
      );
    }
    const mine = ++this.utterance;
    this.requestedAt = Date.now();
    this.chunkStartedAt = null;
    this.elapsedMs = 0;
    this.inProgress = true;
    // A late voice lookup must never resurrect a superseded request.
    void Promise.all([this.voiceLookup, getSpokenLanguage()]).then(([, mode]) => {
      if (mine !== this.utterance) return;
      const chunks = chunkSpeakableText(clean, Speech.maxSpeechInputLength);
      if (chunks.length === 0) return;
      const voice = this.voiceFor(mode);
      this.metrics = {
        provider: 'device',
        modelOrVoice: voice ?? 'System default',
        locale: this.voices.find((candidate) => candidate.identifier === voice)?.language
          ?? 'System default',
        latencyMs: null,
        audioDurationMs: null,
        error: null,
      };
      voiceDiagnostic('tts.device.voice.selected', {
        voiceIdentifier: voice ?? 'system-default',
        locale: this.metrics.locale,
      });
      this.speakChunks(chunks, 0, mine, voice);
    });
  }

  private voiceFor(mode: SpokenLanguageMode): string | undefined {
    if (!this.voiceByMode.has(mode)) {
      this.voiceByMode.set(mode, pickCoachVoice(this.voices, ttsLanguagesFor(mode)));
    }
    return this.voiceByMode.get(mode);
  }

  private speakChunks(chunks: string[], index: number, utterance: number, voice: string | undefined): void {
    if (utterance !== this.utterance) return;
    const next = () => {
      if (utterance !== this.utterance) return;
      if (index + 1 < chunks.length) this.speakChunks(chunks, index + 1, utterance, voice);
      else {
        this.inProgress = false;
        if (this.metrics) {
          this.metrics = { ...this.metrics, audioDurationMs: this.elapsedMs };
        }
        this.emitState('idle');
      }
    };
    Speech.speak(chunks[index], {
      voice,
      rate: TTS_RATE,
      pitch: TTS_PITCH,
      onStart: () => {
        if (utterance !== this.utterance) return;
        noteTtsPlaybackStart();
        voiceDiagnostic('tts.device.playback.started');
        this.chunkStartedAt = Date.now();
        if (this.metrics && this.metrics.latencyMs === null) {
          this.metrics = { ...this.metrics, latencyMs: Date.now() - this.requestedAt };
        }
        this.emitState('speaking');
      },
      onDone: () => {
        voiceDiagnostic('tts.device.playback.chunk_finished');
        this.recordChunkDuration();
        next();
      },
      onStopped: () => {
        if (utterance !== this.utterance) return;
        voiceDiagnostic('tts.device.playback.interrupted');
        this.recordChunkDuration();
        this.inProgress = false;
        if (this.metrics) {
          this.metrics = {
            ...this.metrics,
            audioDurationMs: this.elapsedMs,
            error: 'Playback interrupted.',
          };
        }
        this.emitState('idle');
      },
      onError: (error) => {
        if (utterance !== this.utterance) return;
        noteTtsTimingError(error);
        voiceDiagnostic('tts.device.playback.error', {
          errorName: error instanceof Error ? error.name : 'SpeechError',
        });
        const message = error?.message ?? 'Speech playback failed.';
        this.recordChunkDuration();
        this.inProgress = false;
        if (this.metrics) {
          this.metrics = {
            ...this.metrics,
            latencyMs: this.metrics.latencyMs ?? Date.now() - this.requestedAt,
            audioDurationMs: this.elapsedMs,
            error: message,
          };
        }
        this.emitError(message);
        this.emitState('error');
      },
    });
  }

  async stop(): Promise<void> {
    voiceDiagnostic('tts.device.stop.request');
    this.utterance++;
    if (this.inProgress && this.metrics) {
      this.recordChunkDuration();
      this.metrics = {
        ...this.metrics,
        audioDurationMs: this.elapsedMs,
        error: 'Playback interrupted.',
      };
    }
    this.inProgress = false;
    this.emitState('idle');
    await Speech.stop();
  }

  isSpeaking(): Promise<boolean> {
    return Speech.isSpeakingAsync();
  }

  async getCapabilities(): Promise<TtsCapabilities> {
    let languages: string[] = [];
    try {
      const voices = await Speech.getAvailableVoicesAsync();
      languages = [...new Set(voices.map((voice) => voice.language))];
    } catch {
      languages = [];
    }
    const normalized = languages.map((language) => language.toLowerCase());
    return {
      languages,
      hasEnglishVoice: normalized.some((language) => language.startsWith('en')),
      hasPidginVoice: normalized.some((language) => language.startsWith('pcm')),
      pauseResume: Platform.OS !== 'android',
      // Device voices; some engines may stream audio over the network.
      processing: 'mixed',
    };
  }

  getLastPlaybackMetrics(): TtsPlaybackMetrics | null {
    return this.metrics;
  }

  onState(listener: (state: TtsPlaybackState) => void): Unsubscribe {
    this.stateListeners.add(listener);
    return () => {
      this.stateListeners.delete(listener);
    };
  }

  onError(listener: (message: string) => void): Unsubscribe {
    this.errorListeners.add(listener);
    return () => {
      this.errorListeners.delete(listener);
    };
  }

  private emitState(state: TtsPlaybackState): void {
    this.stateListeners.forEach((listener) => listener(state));
  }

  private emitError(message: string): void {
    this.errorListeners.forEach((listener) => listener(message));
  }

  private recordChunkDuration(): void {
    if (this.chunkStartedAt === null) return;
    this.elapsedMs += Date.now() - this.chunkStartedAt;
    this.chunkStartedAt = null;
  }
}
