import {
  ExpoSpeechRecognitionModule,
  type ExpoSpeechRecognitionErrorEvent,
  type ExpoSpeechRecognitionOptions,
} from 'expo-speech-recognition';

import type {
  SpeechCapabilities,
  SpeechError,
  SpeechErrorCode,
  SpeechService,
  SpeechServiceOptions,
  SpeechState,
  SpeechTranscript,
  Unsubscribe,
} from './types';
import { diagnosticErrorName, voiceDiagnostic } from './voiceDiagnostics';

/** Bound for the locale probe; the UI never waits longer than this. */
const CAPABILITY_PROBE_MS = 3000;

function mapErrorCode(event: ExpoSpeechRecognitionErrorEvent): SpeechErrorCode {
  switch (event.error) {
    case 'not-allowed':
      return 'permission';
    case 'no-speech':
    case 'speech-timeout':
      return 'no-speech';
    case 'network':
      return 'network';
    case 'busy':
      return 'busy';
    case 'service-not-allowed':
    case 'language-not-supported':
    case 'audio-capture':
      return 'unavailable';
    case 'aborted':
    case 'interrupted':
      return 'interrupted';
    default:
      return 'unknown';
  }
}

type Listener<T> = (value: T) => void;

/**
 * On-device speech recognition via the official Expo module
 * (Android SpeechRecognizer / iOS SFSpeechRecognizer).
 * No audio is stored or uploaded by ELVYN; recognition runs through
 * the OS speech service, which may use the network.
 */
export class ExpoSpeechService implements SpeechService {
  readonly providerName = 'expo-speech-recognition';

  async requestPermissions(): Promise<boolean> {
    voiceDiagnostic('permission.request.begin');
    try {
      const result = await ExpoSpeechRecognitionModule.requestPermissionsAsync();
      voiceDiagnostic('permission.request.result', {
        status: result.status,
        granted: result.granted,
        canAskAgain: result.canAskAgain,
      });
      return result.granted;
    } catch (error) {
      voiceDiagnostic('permission.request.error', { errorName: diagnosticErrorName(error) });
      throw error;
    }
  }

  start(options?: SpeechServiceOptions): void {
    const moduleOptions: ExpoSpeechRecognitionOptions = {
      lang: options?.lang ?? 'en-US',
      interimResults: options?.interimResults ?? true,
      continuous: options?.continuous ?? true,
      requiresOnDeviceRecognition: false,
    };
    if (options?.detectLanguage) {
      moduleOptions.androidIntentOptions = {
        EXTRA_ENABLE_LANGUAGE_DETECTION: true,
        ...(options.allowedLanguages
          ? { EXTRA_LANGUAGE_DETECTION_ALLOWED_LANGUAGES: options.allowedLanguages }
          : {}),
      };
    }
    let recognitionAvailable: boolean | null = null;
    try {
      recognitionAvailable = ExpoSpeechRecognitionModule.isRecognitionAvailable();
    } catch {
      // The native start call below remains authoritative if this probe fails.
    }
    voiceDiagnostic('recognizer.start.request', {
      locale: moduleOptions.lang,
      continuous: moduleOptions.continuous,
      interimResults: moduleOptions.interimResults,
      detectLanguage: Boolean(options?.detectLanguage),
      recognitionAvailable,
    });
    try {
      ExpoSpeechRecognitionModule.start(moduleOptions);
      voiceDiagnostic('recognizer.start.invoked');
    } catch (error) {
      voiceDiagnostic('recognizer.start.throw', { errorName: diagnosticErrorName(error) });
      throw error;
    }
  }

  stop(): void {
    voiceDiagnostic('recognizer.stop.request');
    ExpoSpeechRecognitionModule.stop();
  }

  abort(): void {
    voiceDiagnostic('recognizer.abort.request');
    ExpoSpeechRecognitionModule.abort();
  }

  async getState(): Promise<SpeechState> {
    const state = await ExpoSpeechRecognitionModule.getStateAsync();
    if (state === 'inactive') return 'idle';
    if (state === 'recognizing') return 'listening';
    return state;
  }

  /**
   * Capability probe with a bounded wait: a stalled speech service must
   * never wedge the UI. On timeout the safest honest answer is "unknown
   * device, default English locale".
   */
  async getCapabilities(): Promise<SpeechCapabilities> {
    const fallback: SpeechCapabilities = {
      locales: [],
      installedLocales: [],
      supportsLocaleSelection: true,
      supportsLanguageDetection: false,
      supportsCodeSwitching: false,
      streaming: false,
      processing: 'unknown',
      services: [],
    };
    let timer: ReturnType<typeof setTimeout> | null = null;
    try {
      const timeout = new Promise<SpeechCapabilities>((resolve) => {
        timer = setTimeout(() => {
          voiceDiagnostic('recognizer.capabilities.timeout', {
            timeoutMs: CAPABILITY_PROBE_MS,
          });
          resolve(fallback);
        }, CAPABILITY_PROBE_MS);
      });
      const probed = await Promise.race([this.probeCapabilities(), timeout]);
      return probed;
    } catch (error) {
      voiceDiagnostic('recognizer.capabilities.error', {
        errorName: diagnosticErrorName(error),
      });
      return fallback;
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  private async probeCapabilities(): Promise<SpeechCapabilities> {
    let locales: string[] = [];
    let installedLocales: string[] = [];
    let services: string[] = [];
    let recognitionAvailable: boolean | null = null;
    let defaultService = '';
    try {
      recognitionAvailable = ExpoSpeechRecognitionModule.isRecognitionAvailable();
    } catch (error) {
      voiceDiagnostic('recognizer.availability.error', {
        errorName: diagnosticErrorName(error),
      });
    }
    try {
      services = ExpoSpeechRecognitionModule.getSpeechRecognitionServices();
    } catch (error) {
      voiceDiagnostic('recognizer.services.error', {
        errorName: diagnosticErrorName(error),
      });
      services = [];
    }
    try {
      defaultService = ExpoSpeechRecognitionModule.getDefaultRecognitionService().packageName;
    } catch (error) {
      voiceDiagnostic('recognizer.default_service.error', {
        errorName: diagnosticErrorName(error),
      });
    }
    try {
      const reported = await ExpoSpeechRecognitionModule.getSupportedLocales({});
      locales = reported.locales ?? [];
      installedLocales = reported.installedLocales ?? [];
    } catch (error) {
      voiceDiagnostic('recognizer.locales.error', {
        errorName: diagnosticErrorName(error),
      });
      locales = [];
      installedLocales = [];
    }
    voiceDiagnostic('recognizer.capabilities.result', {
      recognitionAvailable,
      services: services.join(','),
      defaultService,
      supportedLocaleCount: locales.length,
      installedLocaleCount: installedLocales.length,
    });
    return {
      locales,
      installedLocales,
      supportsLocaleSelection: true,
      // The module exposes the detection extras; the OS decides whether
      // to honor them (newer Android only, OS languages only).
      supportsLanguageDetection: true,
      supportsCodeSwitching: false,
      streaming: false,
      // The OS speech service may send audio to the network.
      processing: 'mixed',
      services,
    };
  }

  onTranscript(listener: Listener<SpeechTranscript>): Unsubscribe {
    const subscription = ExpoSpeechRecognitionModule.addListener('result', (event) => {
      const transcript = event.results[0]?.transcript ?? '';
      voiceDiagnostic('recognizer.event.result', {
        isFinal: event.isFinal,
        resultCount: event.results.length,
        transcriptLength: transcript.length,
      });
      listener({
        text: transcript,
        isFinal: event.isFinal,
        confidence: event.results[0]?.confidence ?? -1,
      });
    });
    return () => subscription.remove();
  }

  onError(listener: Listener<SpeechError>): Unsubscribe {
    const subscription = ExpoSpeechRecognitionModule.addListener('error', (event) => {
      voiceDiagnostic('recognizer.event.error', {
        nativeCode: event.error,
        messageLength: event.message?.length ?? 0,
        mappedCode: mapErrorCode(event),
      });
      listener({ code: mapErrorCode(event), detail: event.message });
    });
    return () => subscription.remove();
  }

  onStateChange(listener: Listener<SpeechState>): Unsubscribe {
    const startSub = ExpoSpeechRecognitionModule.addListener('start', () => {
      voiceDiagnostic('recognizer.event.start');
      listener('listening');
    });
    const endSub = ExpoSpeechRecognitionModule.addListener('end', () => {
      voiceDiagnostic('recognizer.event.end');
      listener('idle');
    });
    return () => {
      startSub.remove();
      endSub.remove();
    };
  }
}
