import { useCallback, useRef, useState } from 'react';
import { Alert } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import { NativeStackScreenProps } from '@react-navigation/native-stack';
import { RootStackParamList } from '../navigation/AppNavigator';
import {
  getAutoSpeak,
  getLastTtsTiming,
  getSpokenLanguage,
  getTtsSampleReports,
  saveTtsSampleReport,
  setAutoSpeak,
  setSpokenLanguage,
  type TtsSampleReport,
} from '../services/preferences';
import { formatAutoSpeakTiming } from '../services/voice/ttsLatency';
import {
  describeTtsFailure,
  getSpeechService,
  getSelectedTtsProvider,
  getTtsController,
  languageSubtitle,
  selectTtsProvider,
} from '../services/voice';
import type {
  SpeechCapabilities,
  SpokenLanguageMode,
  TtsCapabilities,
  TtsProvider,
} from '../services/voice';
import { TTS_SAMPLE_TEXT } from '../services/voice/sampleText';
import SettingsPage from '../components/settings/SettingsPage';
import { SettingsGroup, SettingsRow } from '../components/settings/SettingsRow';

type Props = NativeStackScreenProps<RootStackParamList, 'VoiceSettings'>;

const SAMPLE_ID = 'voice-sample';
const PROVIDERS: Array<{
  id: TtsProvider;
  title: string;
  subtitle: string;
  icon: 'phone-portrait-outline' | 'sparkles-outline';
}> = [
  {
    id: 'device',
    title: 'Device Voice',
    subtitle: 'Expo Speech uses the voice installed on this phone.',
    icon: 'phone-portrait-outline',
  },
  {
    id: 'gemini',
    title: 'Gemini TTS',
    subtitle: "Generate speech through Elvyn's server and Google Gemini.",
    icon: 'sparkles-outline',
  },
];

const LANGUAGE_ROWS: Array<{ mode: SpokenLanguageMode; title: string }> = [
  { mode: 'english', title: 'English' },
  { mode: 'pidgin', title: 'Nigerian Pidgin' },
  { mode: 'follow-me', title: 'Follow my speech' },
];

export default function VoiceSettingsScreen({ navigation }: Props) {
  const [autoSpeak, setAutoSpeakValue] = useState(true);
  const [samplePlaying, setSamplePlaying] = useState(false);
  const [sampleProvider, setSampleProvider] = useState<TtsProvider | null>(null);
  const [provider, setProvider] = useState<TtsProvider>('device');
  const [providerSaving, setProviderSaving] = useState(false);
  const [reports, setReports] = useState<Partial<Record<TtsProvider, TtsSampleReport>>>({});
  const [timingSummary, setTimingSummary] = useState('No auto-speak timing recorded yet.');
  const sampleProviderRef = useRef<TtsProvider | null>(null);
  const sampleStartedRef = useRef(false);
  const [language, setLanguage] = useState<SpokenLanguageMode>('english');
  const [sttCaps, setSttCaps] = useState<SpeechCapabilities | null>(null);
  const [ttsCaps, setTtsCaps] = useState<TtsCapabilities | null>(null);

  useFocusEffect(
    useCallback(() => {
      getAutoSpeak().then(setAutoSpeakValue);
      getSpokenLanguage().then(setLanguage);
      getSelectedTtsProvider().then(setProvider);
      getTtsSampleReports().then(setReports);
      getLastTtsTiming().then((report) => setTimingSummary(formatAutoSpeakTiming(report)));
      getSpeechService().getCapabilities().then(setSttCaps, () => setSttCaps(null));
      getTtsController().getCapabilities().then(setTtsCaps, () => setTtsCaps(null));
      const off = getTtsController().onChange((snapshot) => {
        if (snapshot.activeId === SAMPLE_ID) {
          sampleStartedRef.current = true;
          setSamplePlaying(snapshot.status === 'loading' || snapshot.status === 'speaking');
        } else if (!sampleStartedRef.current) {
          return;
        }
        if (snapshot.status !== 'idle' && snapshot.status !== 'error') return;

        const testedProvider = sampleProviderRef.current;
        if (testedProvider && sampleStartedRef.current) {
          const metrics = getTtsController().getLastPlaybackMetrics(testedProvider);
          if (metrics) {
            void saveTtsSampleReport(testedProvider, metrics).then(
              () => getTtsSampleReports().then(setReports),
              () => Alert.alert('Test finished', 'The playback result could not be saved on this device.'),
            );
          }
        }
        sampleStartedRef.current = false;
        sampleProviderRef.current = null;
        setSampleProvider(null);
        if (snapshot.status === 'error') {
          const message = snapshot.error ?? 'Speech playback failed.';
          const failure = testedProvider === 'gemini'
            ? describeTtsFailure(snapshot.error)
            : null;
          const actions = testedProvider === 'gemini'
            ? [
                { text: 'Keep Gemini', style: 'cancel' as const },
                {
                  text: 'Switch to Device Voice',
                  onPress: () => void changeProvider('device'),
                },
              ]
            : [{ text: 'OK' }];
          Alert.alert(failure?.title ?? "Couldn't play the sample", failure?.body ?? message, actions);
        }
      });
      return () => {
        off();
        const controller = getTtsController();
        if (controller.getSnapshot().activeId === SAMPLE_ID) void controller.stop();
      };
    }, []),
  );

  function toggleAutoSpeak(next: boolean) {
    setAutoSpeakValue(next);
    setAutoSpeak(next).catch(() => setAutoSpeakValue(!next));
  }

  function selectLanguage(next: SpokenLanguageMode) {
    if (next === language) return;
    const previous = language;
    setLanguage(next);
    setSpokenLanguage(next).catch(() => setLanguage(previous));
  }

  async function changeProvider(next: TtsProvider) {
    if (providerSaving || next === provider) return;
    setProviderSaving(true);
    try {
      await selectTtsProvider(next);
      setProvider(next);
      getTtsController().getCapabilities().then(setTtsCaps, () => setTtsCaps(null));
    } catch {
      Alert.alert('Could not change voice provider', 'Your current provider is unchanged. Please try again.');
    } finally {
      setProviderSaving(false);
    }
  }

  function confirmGeminiProvider() {
    Alert.alert(
      'Use Gemini TTS?',
      "Gemini TTS sends the text of spoken replies to Elvyn's backend and Google to generate audio. Replies may contain personal information. Google may use API inputs to improve products on its free tier; paid-tier requests are not used for that, per Google's current terms. We cannot confirm the server's billing tier in the app. Gemini requires AI processing to be enabled in Security & Privacy. The sample uses only synthetic text.",
      [
        { text: 'Cancel', style: 'cancel' },
        { text: 'Use Gemini TTS', onPress: () => void changeProvider('gemini') },
      ],
    );
  }

  function handleProviderPress(next: TtsProvider) {
    if (next === 'gemini') confirmGeminiProvider();
    else void changeProvider(next);
  }

  function handleSample(sample: TtsProvider) {
    const controller = getTtsController();
    if (samplePlaying && sampleProvider === sample) {
      void controller.stop();
    } else {
      setSampleProvider(sample);
      sampleProviderRef.current = sample;
      sampleStartedRef.current = false;
      setSamplePlaying(true);
      void controller.speakMessage(SAMPLE_ID, TTS_SAMPLE_TEXT, sample).then((result) => {
        if (result === 'empty') {
          sampleProviderRef.current = null;
          setSampleProvider(null);
          setSamplePlaying(false);
        }
      });
    }
  }

  function reportSubtitle(sample: TtsProvider): string {
    const report = reports[sample];
    if (!report) return 'No test recorded yet.';
    const duration = report.audioDurationMs === null
      ? 'duration unavailable'
      : `${(report.audioDurationMs / 1000).toFixed(1)} s audio`;
    const latency = report.latencyMs === null
      ? 'latency unavailable'
      : `${report.latencyMs} ms latency`;
    const status = report.error ? `Error: ${report.error}` : 'Completed';
    return `${report.modelOrVoice} | ${report.locale} | ${latency} | ${duration} | ${status}`;
  }

  return (
    <SettingsPage title="Voice" onBack={() => navigation.goBack()}>
      <SettingsGroup
        label="Spoken language"
        footer="Your choice applies to voice input and playback, and never changes unless you choose it. Elvyn's written replies stay in English for now."
      >
        {LANGUAGE_ROWS.map((row, index) => (
          <SettingsRow
            key={row.mode}
            icon={row.mode === 'english' ? 'language-outline' : row.mode === 'pidgin' ? 'chatbubbles-outline' : 'ear-outline'}
            title={row.title}
            subtitle={languageSubtitle(row.mode, sttCaps, ttsCaps)}
            value={language === row.mode ? '✓' : undefined}
            onPress={() => selectLanguage(row.mode)}
            last={index === LANGUAGE_ROWS.length - 1}
          />
        ))}
      </SettingsGroup>

      <SettingsGroup
        label="Spoken responses"
        footer={`Gemini sends spoken reply text to the backend and Google for audio generation. Gemini playback requires AI processing consent. Both tests use: "${TTS_SAMPLE_TEXT}"`}
      >
        {PROVIDERS.map((item) => (
          <SettingsRow
            key={item.id}
            icon={item.icon}
            title={item.title}
            subtitle={item.subtitle}
            value={provider === item.id ? 'Selected' : undefined}
            onPress={() => handleProviderPress(item.id)}
            loading={providerSaving}
            last={false}
          />
        ))}
        <SettingsRow
          icon="volume-high-outline"
          title="Read replies aloud"
          subtitle="Automatically speak every new reply"
          switchValue={autoSpeak}
          onSwitch={toggleAutoSpeak}
        />
        <SettingsRow
          icon="timer-outline"
          title="Last auto-speak timing"
          subtitle={timingSummary}
        />
        {PROVIDERS.map((item, index) => {
          const isPlaying = samplePlaying && sampleProvider === item.id;
          return (
            <SettingsRow
              key={`sample-${item.id}`}
              icon={isPlaying ? 'stop-outline' : 'play-outline'}
              title={isPlaying ? `Stop ${item.title} sample` : `Test ${item.title}`}
              subtitle={reportSubtitle(item.id)}
              onPress={() => handleSample(item.id)}
              last={index === PROVIDERS.length - 1}
            />
          );
        })}
      </SettingsGroup>

      <SettingsGroup label="How voice works">
        <SettingsRow
          icon="mic-outline"
          title="Listening"
          subtitle="Your phone's speech service hears you and may use the network. Elvyn never stores your audio."
        />
        <SettingsRow
          icon="volume-high-outline"
          title="Spoken replies"
          subtitle={provider === 'device'
            ? 'Read aloud on this phone with its installed voices.'
            : 'Gemini generates reply audio through the server; switching back to Device Voice is always available.'}
          last
        />
      </SettingsGroup>
    </SettingsPage>
  );
}
