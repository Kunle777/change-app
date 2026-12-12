import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, AppState, Text, TouchableOpacity } from 'react-native';
import { useFocusEffect, useIsFocused } from '@react-navigation/native';
import { Ionicons } from '@expo/vector-icons';
import {
  startListening,
  stopListening,
  requestSpeechPermissions,
  useSpeechRecognitionEvent,
} from '../services/VoiceCapture';
import { getSpokenLanguage } from '../services/preferences';
import { DictationSession, getSpeechService, getTtsController, resolveRecognitionLocale } from '../services/voice';
import { diagnosticErrorName, voiceDiagnostic } from '../services/voice/voiceDiagnostics';
import { useColors } from '../theme/colors';

type Props = {
  onTranscript: (text: string) => void;
  onFinalTranscript?: (text: string) => void;
  onError?: () => void;
};

// Recognition events are module-global and several buttons can share one
// screen (check-in goal + reflection, task title + description): only the
// button that started the live capture may consume its events, so one
// utterance never lands in two fields at once.
let captureOwner: number | null = null;
let captureSeq = 0;

export default function VoiceCaptureButton({ onTranscript, onFinalTranscript, onError }: Props) {
  const colors = useColors();
  const [isListening, setIsListening] = useState(false);
  // Recognition events are global to the module, but tab screens stay
  // mounted: only our own focused session may drive this button.
  const focused = useIsFocused();
  const focusedRef = useRef(focused);
  focusedRef.current = focused;
  const listeningRef = useRef(false);
  const sessionRef = useRef<DictationSession | null>(null);
  const idRef = useRef<number | null>(null);
  if (idRef.current === null) idRef.current = ++captureSeq;

  const setListening = (value: boolean) => {
    listeningRef.current = value;
    setIsListening(value);
  };

  const stopCapture = useCallback(() => {
    if (!listeningRef.current) return;
    voiceDiagnostic('dictation.stop.request', { owner: idRef.current });
    listeningRef.current = false;
    setIsListening(false);
    // Ownership stays ours through the collect window so the late final
    // still passes the result guard below.
    sessionRef.current?.stop();
    stopListening();
  }, []);

  const abandonCapture = useCallback(() => {
    voiceDiagnostic('dictation.abandon', {
      owner: idRef.current,
      ownsCapture: captureOwner === idRef.current,
    });
    stopCapture();
    if (captureOwner === idRef.current) captureOwner = null;
    sessionRef.current?.dispose();
    sessionRef.current = null;
  }, [stopCapture]);

  // These hooks subscribe to native events for as long as this component
  // is mounted — they don't need to be inside handleStart/handleStop.
  useSpeechRecognitionEvent('start', () => {
    if (!focusedRef.current) return;
    if (captureOwner !== idRef.current) {
      voiceDiagnostic('dictation.native_start.foreign_owner', {
        owner: idRef.current,
        captureOwned: captureOwner !== null,
      });
      // Another capture owns the engine: stand down without consuming.
      // Text already streamed into our field stays; nothing is duplicated.
      sessionRef.current?.dispose();
      sessionRef.current = null;
      setListening(false);
      return;
    }
    voiceDiagnostic('dictation.native_start.owned', { owner: idRef.current });
    sessionRef.current?.dispose();
    sessionRef.current = new DictationSession({
      onText: (text) => onTranscript(text),
      onFinalSegment: (segment) => onFinalTranscript?.(segment),
    });
    setListening(true);
  });

  // 'end' is intentionally unguarded: it can only turn a live session off.
  useSpeechRecognitionEvent('end', () => {
    voiceDiagnostic('dictation.native_end', {
      owner: idRef.current,
      ownsCapture: captureOwner === idRef.current,
    });
    if (captureOwner === idRef.current) captureOwner = null;
    sessionRef.current?.handleEvent({ kind: 'ended' });
    setListening(false);
  });

  useSpeechRecognitionEvent('result', (event) => {
    if (!focusedRef.current || !listeningRef.current) return;
    if (captureOwner !== idRef.current) return;
    sessionRef.current?.handleEvent({
      kind: 'transcript',
      text: event.results[0]?.transcript ?? '',
      isFinal: event.isFinal,
    });
  });

  useSpeechRecognitionEvent('error', (event) => {
    if (!focusedRef.current || !listeningRef.current) return;
    voiceDiagnostic('dictation.native_error', {
      owner: idRef.current,
      code: event.error,
      messageLength: event.message?.length ?? 0,
    });
    console.warn('Speech recognition error:', event.error, event.message);
    setListening(false);
    sessionRef.current?.dispose();
    sessionRef.current = null;
    onError?.();
  });

  // Tab screens stay mounted: never keep the microphone live for a screen
  // the user has left, or while the app is in the background.
  useFocusEffect(
    useCallback(() => () => {
      abandonCapture();
    }, [abandonCapture]),
  );

  useEffect(() => {
    const subscription = AppState.addEventListener('change', (state) => {
      if (state === 'background') abandonCapture();
    });
    return () => subscription.remove();
  }, [abandonCapture]);

  useEffect(() => () => {
    // Unmounting must never orphan a live engine session: stop it when we
    // own it. Already-streamed text stays in the field.
    if (captureOwner === idRef.current) {
      captureOwner = null;
      stopListening();
    }
    sessionRef.current?.dispose();
    sessionRef.current = null;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handlePress() {
    if (listeningRef.current) {
      stopCapture();
      return;
    }

    voiceDiagnostic('dictation.start.tap', { owner: idRef.current });
    const granted = await requestSpeechPermissions();
    voiceDiagnostic('dictation.permission.result', { owner: idRef.current, granted });
    if (!granted) {
      Alert.alert(
        'Microphone permission needed',
        'Enable microphone access in Settings to use voice capture.',
      );
      return;
    }

    // The microphone must never hear our own speaker.
    void getTtsController().stop();
    // Last tap wins: a second button on this screen takes over cleanly.
    captureOwner = idRef.current;
    try {
      const [mode, capabilities] = await Promise.all([
        getSpokenLanguage(),
        getSpeechService().getCapabilities(),
      ]);
      const resolved = resolveRecognitionLocale(mode, capabilities);
      voiceDiagnostic('dictation.capabilities.ready', {
        owner: idRef.current,
        locale: resolved.locale,
        serviceCount: capabilities.services.length,
      });
      startListening({
        lang: resolved.locale,
        detectLanguage: resolved.detectLanguage,
        allowedLanguages: resolved.allowedLanguages,
      });
      voiceDiagnostic('dictation.start.invoked', { owner: idRef.current });
    } catch (error) {
      voiceDiagnostic('dictation.capabilities.error', {
        owner: idRef.current,
        errorName: diagnosticErrorName(error),
      });
      startListening();
    }
  }

  return (
    <TouchableOpacity
      onPress={handlePress}
      accessibilityRole="button"
      accessibilityLabel={isListening ? 'Stop voice capture' : 'Start voice capture'}
      style={{
        minHeight: 44,
        flexDirection: 'row',
        alignItems: 'center',
        justifyContent: 'center',
        backgroundColor: isListening ? `${colors.danger}18` : colors.primarySoft,
        paddingHorizontal: 16,
        borderRadius: 22,
      }}
    >
      <Ionicons
        name={isListening ? 'stop-circle-outline' : 'mic-outline'}
        size={18}
        color={isListening ? colors.danger : colors.primary}
      />
      <Text
        maxFontSizeMultiplier={1.2}
        style={{
          color: isListening ? colors.danger : colors.primary,
          fontSize: 14,
          lineHeight: 20,
          fontWeight: '600',
          marginLeft: 7,
        }}
      >
        {isListening ? 'Stop' : 'Speak'}
      </Text>
    </TouchableOpacity>
  );
}
