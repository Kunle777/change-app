import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ActivityIndicator, Alert, AppState, FlatList, Platform, Text, TextInput, TouchableOpacity, View } from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { KeyboardAvoidingView } from 'react-native-keyboard-controller';
import { useFocusEffect } from '@react-navigation/native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { Ionicons } from '@expo/vector-icons';
import * as Crypto from 'expo-crypto';
import ChatBubble from '../components/ai/ChatBubble';
import ChatEmptyState from '../components/ai/ChatEmptyState';
import HistorySheet from '../components/ai/HistorySheet';
import TypingIndicator from '../components/ai/TypingIndicator';
import type { ChatMessage } from '../components/ai/chatTypes';
import ElvynMascot from '../components/ElvynMascot';
import {
  confirmChatAction,
  getChatConversation,
  getChatConversations,
  getEveningSummary,
  getPendingChatActions,
  rejectChatAction,
  sendChatMessage,
  AIClientError,
} from '../services/ai';
import type { ChatConversation } from '../services/ai';
import { supabase } from '../services/supabase';
import { getMyProfile } from '../services/users';
import { getAutoSpeak, getSpokenLanguage } from '../services/preferences';
import { cancelTaskReminder, rescheduleTaskReminder } from '../services/notifications';
import {
  DictationSession,
  friendlySpeechErrorMessage,
  getSelectedTtsProvider,
  getSpeechService,
  getTtsController,
  resolveRecognitionLocale,
  selectTtsProvider,
} from '../services/voice';
import type { TtsSnapshot } from '../services/voice';
import { formatClock } from '../utils/chatFormat';
import { mapConversationMessages, outcomeText } from '../utils/chatMessages';
import { useColors } from '../theme/colors';

const NEW_CONVERSATION = 'new';
const FRIENDLY_ERROR = "Elvyn couldn't complete that request. Please try again.";
const HISTORY_ERROR = "We couldn't load your conversations. Please try again.";

const activeKey = (userId: string) => `elvyn_ai_active_conversation:${userId}`;

export default function AIScreen() {
  const colors = useColors();
  const insets = useSafeAreaInsets();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [decidingId, setDecidingId] = useState<string | null>(null);
  const decidingRef = useRef<string | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [conversations, setConversations] = useState<ChatConversation[]>([]);
  const [historyVisible, setHistoryVisible] = useState(false);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [restoring, setRestoring] = useState(true);
  const [firstName, setFirstName] = useState('');
  const [listening, setListening] = useState(false);
  const [voiceHint, setVoiceHint] = useState<string | null>(null);
  const listeningRef = useRef(false);
  // stop() still delivers one final transcript: ignore it after send, but
  // expect it after a manual mic stop. Never accept another screen's audio.
  const suppressTranscriptRef = useRef(false);
  const expectingFinalRef = useRef(false);
  const focusRef = useRef(true);
  // Recognition events are module-global: this is true only between our
  // own mic tap and our own stop/error/end, so only our own dictation
  // session flips the dictation mic indicator.
  const micOwnedRef = useRef(false);
  const dictationRef = useRef<DictationSession | null>(null);
  const idRef = useRef(0);
  const listRef = useRef<FlatList<ChatMessage>>(null);
  const ttsController = getTtsController();
  const [ttsSnapshot, setTtsSnapshot] = useState<TtsSnapshot>(() => ttsController.getSnapshot());

  useEffect(() => {
    const service = getSpeechService();
    const offTranscript = service.onTranscript((transcript) => {
      if (!transcript.text) return;
      if (!focusRef.current || suppressTranscriptRef.current) return;
      if (!listeningRef.current) {
        if (!expectingFinalRef.current) return;
        // Only a final closes the post-stop window: an interim must pass
        // through without starving the collect window of a later final.
        if (transcript.isFinal) expectingFinalRef.current = false;
      }
      dictationRef.current?.handleEvent({
        kind: 'transcript',
        text: transcript.text,
        isFinal: transcript.isFinal,
      });
    });
    const offError = service.onError((error) => {
      if (!focusRef.current) return;
      if (!listeningRef.current && !expectingFinalRef.current) return;
      listeningRef.current = false;
      micOwnedRef.current = false;
      expectingFinalRef.current = false;
      setListening(false);
      if (error.code === 'permission') {
        Alert.alert(
          'Microphone needed',
          friendlySpeechErrorMessage(error.code),
          [{ text: 'OK' }],
        );
      } else {
        setVoiceHint(friendlySpeechErrorMessage(error.code));
      }
    });
    const offState = service.onStateChange((state) => {
      if (!focusRef.current) return;
      const active = state === 'listening';
      // A foreign session starting must not flip our mic indicator; ends
      // always apply because they can only turn a live session off.
      if (active && !micOwnedRef.current) return;
      listeningRef.current = active;
      if (!active) {
        micOwnedRef.current = false;
        expectingFinalRef.current = false;
        dictationRef.current?.handleEvent({ kind: 'ended' });
      }
      setListening(active);
    });
    return () => {
      offTranscript();
      offError();
      offState();
      dictationRef.current?.dispose();
      dictationRef.current = null;
      service.abort();
    };
  }, []);

  const stopVoice = useCallback(() => {
    if (!listeningRef.current) return;
    listeningRef.current = false;
    micOwnedRef.current = false;
    expectingFinalRef.current = true;
    setListening(false);
    dictationRef.current?.stop();
    getSpeechService().stop();
  }, []);

  useEffect(() => {
    const offChange = ttsController.onChange((snapshot) => {
      setTtsSnapshot(snapshot);
      if (snapshot.status === 'error') {
        setVoiceHint(snapshot.error ?? "Elvyn couldn't read that aloud. Please try again.");
      } else if (snapshot.status === 'loading' || snapshot.status === 'speaking') {
        setVoiceHint(null);
      }
    });
    const offFailure = ttsController.onFailure((message, activeId) => {
      if (!focusRef.current || !activeId) return;
      void getSelectedTtsProvider().then((provider) => {
        if (provider !== 'gemini') return;
        Alert.alert(
          'Gemini TTS is unavailable',
          message || 'You can switch back to Device Voice. Your selected provider will not change unless you choose.',
          [
            { text: 'Keep Gemini', style: 'cancel' },
            {
              text: 'Switch to Device Voice',
              onPress: () => void selectTtsProvider('device').catch(() => {
                Alert.alert('Could not switch providers', 'Your selected voice provider is unchanged. Please try again.');
              }),
            },
          ],
        );
      });
    });
    return () => {
      offChange();
      offFailure();
    };
  }, [ttsController]);

  // Tab screens stay mounted, so stop speech whenever the chat loses focus.
  useFocusEffect(
    useCallback(() => {
      focusRef.current = true;
      return () => {
        focusRef.current = false;
        expectingFinalRef.current = false;
        stopVoice();
        void ttsController.stop();
      };
    }, [stopVoice, ttsController]),
  );

  // Never leave the microphone live or audio playing in the background.
  useEffect(() => {
    const subscription = AppState.addEventListener('change', (state) => {
      if (state !== 'background') return;
      stopVoice();
      void ttsController.stop();
    });
    return () => subscription.remove();
  }, [stopVoice, ttsController]);

  const maybeAutoSpeak = useCallback(async (id: string, text: string, chatCompleteAt: number) => {
    if (await getAutoSpeak()) {
      await ttsController.speakMessage(id, text, undefined, { conciseSpoken: true, chatCompleteAt });
    }
  }, [ttsController]);

  const toggleSpeech = useCallback((message: ChatMessage) => {
    stopVoice();
    const active = ttsSnapshot.activeId === message.id
      && ttsSnapshot.status !== 'idle'
      && ttsSnapshot.status !== 'error';
    if (active) {
      void ttsController.stop();
    } else {
      void ttsController.speakMessage(message.id, message.text).then((result) => {
        if (result === 'empty') setVoiceHint('There is nothing to read aloud in that message.');
      });
    }
  }, [stopVoice, ttsController, ttsSnapshot]);

  const toggleVoice = useCallback(async () => {
    void ttsController.stop();
    if (listeningRef.current) {
      stopVoice();
      return;
    }
    setVoiceHint(null);
    const granted = await getSpeechService().requestPermissions();
    if (!granted) {
      Alert.alert(
        'Microphone needed',
        friendlySpeechErrorMessage('permission'),
        [{ text: 'OK' }],
      );
      return;
    }
    try {
      const [mode, capabilities] = await Promise.all([
        getSpokenLanguage(),
        getSpeechService().getCapabilities(),
      ]);
      const resolved = resolveRecognitionLocale(mode, capabilities);
      suppressTranscriptRef.current = false;
      expectingFinalRef.current = false;
      dictationRef.current?.dispose();
      dictationRef.current = new DictationSession({
        onText: (text) => {
          setVoiceHint(null);
          setInput(text);
        },
      });
      listeningRef.current = true;
      micOwnedRef.current = true;
      setListening(true);
      getSpeechService().start({
        lang: resolved.locale,
        interimResults: true,
        continuous: true,
        detectLanguage: resolved.detectLanguage,
        allowedLanguages: resolved.allowedLanguages,
      });
    } catch (error) {
      console.log('Speech start failed:', error);
      listeningRef.current = false;
      micOwnedRef.current = false;
      setListening(false);
      setVoiceHint(friendlySpeechErrorMessage('unknown'));
    }
  }, [stopVoice, ttsController]);

  useEffect(() => {
    let active = true;
    // Name and conversation restore are independent; run them together.
    void getMyProfile().then(
      (profile) => {
        if (active) setFirstName(profile.first_name ?? '');
      },
      () => {
        /* greeting works without a name */
      },
    );
    (async () => {
      const failRestore = (text: string) => {
        if (!active) return;
        setMessages([{
          id: `restore-failed-${Date.now()}`,
          role: 'ai',
          text,
          timestamp: formatClock(new Date()),
        }]);
      };
      try {
        const { data, error } = await supabase.auth.getUser();
        if (error || !data.user) return;
        const stored = await AsyncStorage.getItem(activeKey(data.user.id));
        if (stored === NEW_CONVERSATION) return;
        let available: ChatConversation[] = [];
        try {
          available = await getChatConversations();
        } catch (error) {
          console.log('Restore history list failed:', error);
          if (!stored) {
            failRestore("I couldn't load your conversations. Start a new chat below or try again in a moment.");
            return;
          }
        }
        if (!active) return;
        setConversations(available);
        const targetId = stored ?? available[0]?.id;
        if (!targetId) return;
        const [detailResult, pendingResult] = await Promise.allSettled([
          getChatConversation(targetId),
          getPendingChatActions(targetId),
        ]);
        if (!active) return;
        if (detailResult.status === 'rejected') {
          console.log('Restore conversation failed:', detailResult.reason);
          failRestore("I couldn't load your last conversation. Start a new chat below or open history to retry.");
          return;
        }
        const pendingFailed = pendingResult.status === 'rejected';
        if (pendingFailed) console.log('Restore pending actions failed:', pendingResult.reason);
        setConversationId(detailResult.value.id);
        setMessages(mapConversationMessages(
          detailResult.value,
          pendingFailed ? [] : pendingResult.value,
          pendingFailed,
        ));
        if (stored === null) {
          try {
            await AsyncStorage.setItem(activeKey(data.user.id), detailResult.value.id);
          } catch (error) {
            console.log('Could not remember active conversation:', error);
            setHistoryError('We couldn\u2019t save the open conversation. Your chats are safe; the app may reopen an older one next time.');
          }
        }
      } catch (error) {
        console.log('Restore conversation failed:', error);
        failRestore("I couldn't load your last conversation. Start a new chat below or open history to retry.");
      } finally {
        if (active) setRestoring(false);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (messages.length > 0) requestAnimationFrame(() => listRef.current?.scrollToEnd({ animated: true }));
  }, [messages, sending]);

  const push = useCallback((message: Omit<ChatMessage, 'id' | 'timestamp'>) => {
    idRef.current += 1;
    const id = `${Date.now()}-${idRef.current}-${message.role}`;
    setMessages((prev) => [
      ...prev,
      { ...message, id, timestamp: formatClock(new Date()) },
    ]);
    return id;
  }, []);

  const rememberConversation = useCallback(async (id: string) => {
    try {
      const { data } = await supabase.auth.getUser();
      if (data.user) await AsyncStorage.setItem(activeKey(data.user.id), id);
    } catch (error) {
      console.log('Could not remember active conversation:', error);
    }
  }, []);

  // One shared send path for typed chat and dictation: same pipeline,
  // same consent/memory/usage behavior, same bubbles, same auto-speak.
  // Mirror the task screens: a chat-driven create/update (re)schedules the
  // task's local notification, a chat-driven delete cancels it. Reschedule
  // (cancel-then-set) converges when a confirmation is delivered twice.
  const syncChatReminder = (
    status: string | null | undefined,
    taskId: unknown,
    title: unknown,
    reminderTime: unknown,
    priorityReminder: unknown,
  ) => {
    if (typeof taskId !== 'string') return;
    if (status === 'created' || status === 'updated') {
      if (typeof reminderTime !== 'string') return;
      const when = new Date(reminderTime);
      if (Number.isNaN(when.getTime())) return;
      void rescheduleTaskReminder(
        taskId,
        typeof title === 'string' && title ? title : 'Task',
        when,
        priorityReminder === true,
      );
    } else if (status === 'cancelled') {
      void cancelTaskReminder(taskId);
    }
  };
  const transmit = useCallback(
    async (
      message: string,
      opts?: { alreadyShown?: boolean; requestId?: string },
    ): Promise<{ replyText: string; aiId: string; chatCompleteAt: number } | null> => {
      const requestId = opts?.requestId ?? Crypto.randomUUID();
      if (!opts?.alreadyShown) push({ role: 'user', text: message });
      setInput('');
      setSending(true);
      try {
        const result = await sendChatMessage(message, conversationId, requestId);
        const chatCompleteAt = Date.now();
        if (result.conversation_id) {
          setConversationId(result.conversation_id);
          void rememberConversation(result.conversation_id);
        }
        const aiId = push({
          role: 'ai',
          text: result.message,
          sources: result.memory_sources ?? [],
          pendingActionId: result.pending_action_id ?? undefined,
          pendingActionSummary: result.pending_action_summary ?? undefined,
          pendingActionKind: result.pending_action_kind ?? null,
          pendingActionStatus: result.pending_action_id
            ? (result.pending_action_kind === 'select_task' ? 'selecting' : 'pending')
            : undefined,
        });
        if (result.resolved_action_id && result.resolved_action_status) {
          setMessages((prev) => prev.map((item) => (
            item.role === 'ai' && item.pendingActionId === result.resolved_action_id
              ? { ...item, pendingActionStatus: result.resolved_action_status }
              : item
          )));
          syncChatReminder(
            result.resolved_action_status,
            result.resolved_task_id,
            result.resolved_title,
            result.resolved_reminder_time,
            result.resolved_priority_reminder,
          );
        }
        return { replyText: result.message, aiId, chatCompleteAt };
      } catch (error) {
        const friendlyError = error instanceof AIClientError ? error.message : FRIENDLY_ERROR;
        push({
          role: 'ai',
          text: friendlyError,
          failed: true,
          retryText: message,
          retryRequestId: requestId,
        });
        return null;
      } finally {
        setSending(false);
      }
    },
    [conversationId, push, rememberConversation],
  );

  const send = useCallback(
    async (text: string, opts?: { alreadyShown?: boolean; requestId?: string }) => {
      const message = text.trim();
      if (!message || sending) return;
      stopVoice();
      dictationRef.current?.dispose();
      dictationRef.current = null;
      suppressTranscriptRef.current = true;
      expectingFinalRef.current = false;
      setVoiceHint(null);
      const delivered = await transmit(message, opts);
      if (delivered) void maybeAutoSpeak(delivered.aiId, delivered.replyText, delivered.chatCompleteAt);
    },
    [maybeAutoSpeak, sending, stopVoice, transmit],
  );

  const retry = (failed: ChatMessage) => {
    if (!failed.retryText) return;
    setMessages((prev) => prev.filter((m) => m.id !== failed.id));
    void send(failed.retryText, { alreadyShown: true, requestId: failed.retryRequestId });
  };

  const decide = async (message: ChatMessage, confirm: boolean) => {
    if (
      decidingRef.current !== null
      || !message.pendingActionId
      || message.pendingActionStatus !== 'pending'
    ) return;
    decidingRef.current = message.pendingActionId;
    setDecidingId(message.pendingActionId);
    try {
      const result = confirm ? await confirmChatAction(message.pendingActionId) : await rejectChatAction(message.pendingActionId);
      const displayedStatus = result.status === 'error' && result.retryable
        ? 'pending'
        : result.status;
      setMessages((prev) => prev.map((m) => (m.id === message.id ? { ...m, pendingActionStatus: displayedStatus } : m)));
      if (confirm) {
        syncChatReminder(
          result.status,
          result.task_id,
          result.title,
          result.reminder_time,
          result.priority_reminder,
        );
      }
      push({
        role: 'ai',
        text: outcomeText(result.status, result.title ?? null, result.retryable)
          ?? "That couldn't be completed. Please try again.",
      });
    } catch (error) {
      console.log('Pending action failed:', error);
      push({ role: 'ai', text: "That didn't go through. Please try again in a moment." });
    } finally {
      decidingRef.current = null;
      setDecidingId(null);
    }
  };

  const eveningSummary = async () => {
    if (sending) return;
    push({ role: 'user', text: 'Evening summary' });
    setSending(true);
    try {
      const result = await getEveningSummary();
      const chatCompleteAt = Date.now();
      const summaryId = push({ role: 'ai', text: result.message });
      void maybeAutoSpeak(summaryId, result.message, chatCompleteAt);
    } catch (error) {
      console.log('Evening summary failed:', error);
      push({ role: 'ai', text: "I couldn't put your summary together just now. Please try again in a bit." });
    } finally {
      setSending(false);
    }
  };

  const loadHistory = async () => {
    setLoadingHistory(true);
    setHistoryError(null);
    try {
      setConversations(await getChatConversations());
    } catch (error) {
      console.log('History failed:', error);
      setHistoryError(HISTORY_ERROR);
    } finally {
      setLoadingHistory(false);
    }
  };

  const openHistory = () => {
    setHistoryVisible(true);
    void loadHistory();
  };

  const selectConversation = async (id: string) => {
    setLoadingHistory(true);
    setHistoryError(null);
    try {
      const [detailResult, pendingResult] = await Promise.allSettled([
        getChatConversation(id),
        getPendingChatActions(id),
      ]);
      if (detailResult.status === 'rejected') throw detailResult.reason;
      const pendingFailed = pendingResult.status === 'rejected';
      if (pendingFailed) console.log('Pending actions failed:', pendingResult.reason);
      setConversationId(detailResult.value.id);
      setMessages(mapConversationMessages(
        detailResult.value,
        pendingFailed ? [] : pendingResult.value,
        pendingFailed,
      ));
      setHistoryVisible(false);
      try {
        await rememberConversation(detailResult.value.id);
      } catch (error) {
        console.log('Could not remember active conversation:', error);
        setHistoryError('We couldn\u2019t save the open conversation. Your chats are safe; the app may reopen an older one next time.');
      }
      if (pendingFailed) {
        setHistoryError('That chat opened, but proposal statuses could not be loaded. Open it again to retry.');
      }
    } catch (error) {
      console.log('Open conversation failed:', error);
      setHistoryError("We couldn't open that conversation. Please try again.");
    } finally {
      setLoadingHistory(false);
    }
  };

  const newChat = async () => {
    try {
      const { data } = await supabase.auth.getUser();
      if (data.user) await AsyncStorage.setItem(activeKey(data.user.id), NEW_CONVERSATION);
    } catch (error) {
      console.log('Could not flag new conversation:', error);
    }
    setConversationId(null);
    setMessages([]);
    setInput('');
    setHistoryVisible(false);
    setHistoryError(null);
    stopVoice();
    dictationRef.current?.dispose();
    dictationRef.current = null;
    suppressTranscriptRef.current = true;
    expectingFinalRef.current = false;
    setVoiceHint(null);
  };

  const lastAiIndex = (index: number) => messages[index + 1]?.role !== 'ai';
  const canSend = input.trim().length > 0 && !sending && !restoring;

  return (
    <View style={{ flex: 1, backgroundColor: colors.background }}>
      <View
        style={{
          backgroundColor: colors.heroBg,
          paddingTop: insets.top + 10,
          paddingBottom: 14,
          paddingHorizontal: 16,
          flexDirection: 'row',
          alignItems: 'center',
        }}
      >
        <ElvynMascot variant="supportive" size={34} />
        <View style={{ flex: 1, marginLeft: 10 }}>
          <Text style={{ color: '#fff', fontSize: 18, fontWeight: '800' }}>Ask Elvyn</Text>
          <Text style={{ color: '#C4C0F5', fontSize: 12 }}>Your personal coach</Text>
        </View>
        <TouchableOpacity
          onPress={openHistory}
          disabled={sending || restoring || decidingId !== null}
          accessibilityLabel="Conversation history"
          style={{ padding: 8, marginRight: 4 }}
        >
          <Ionicons name="time-outline" size={22} color="#fff" />
        </TouchableOpacity>
        <TouchableOpacity
          onPress={() => void newChat()}
          disabled={sending || decidingId !== null}
          accessibilityLabel="New chat"
          style={{ padding: 8 }}
        >
          <Ionicons name="create-outline" size={22} color="#fff" />
        </TouchableOpacity>
      </View>

      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : 'height'}>
        {restoring ? (
          <View style={{ flex: 1, alignItems: 'center', justifyContent: 'center' }}>
            <ActivityIndicator color={colors.primary} />
            <Text style={{ color: colors.textMuted, marginTop: 10 }}>Opening your conversation…</Text>
          </View>
        ) : messages.length === 0 ? (
          <ChatEmptyState
            firstName={firstName}
            disabled={sending}
            onPrompt={(text) => void send(text)}
            onEveningSummary={() => void eveningSummary()}
          />
        ) : (
          <FlatList
            ref={listRef}
            data={messages}
            keyExtractor={(item) => item.id}
            contentContainerStyle={{ padding: 16, flexGrow: 1 }}
            keyboardShouldPersistTaps="handled"
            keyboardDismissMode={Platform.OS === 'ios' ? 'interactive' : 'on-drag'}
            renderItem={({ item, index }) => (
              <ChatBubble
                message={item}
                showAvatar={lastAiIndex(index)}
                busy={decidingId !== null && decidingId === item.pendingActionId}
                speechState={
                  ttsSnapshot.activeId === item.id
                  && (ttsSnapshot.status === 'loading' || ttsSnapshot.status === 'speaking')
                    ? ttsSnapshot.status
                    : 'idle'
                }
                onConfirm={(m) => void decide(m, true)}
                onReject={(m) => void decide(m, false)}
                onRetry={retry}
                onSpeechToggle={toggleSpeech}
              />
            )}
            ListFooterComponent={sending ? <TypingIndicator /> : null}
          />
        )}

        {messages.length > 0 && !sending && (
          <View style={{ flexDirection: 'row', paddingHorizontal: 16, paddingBottom: 6 }}>
            <TouchableOpacity
              onPress={() => void eveningSummary()}
              style={{
                flexDirection: 'row',
                alignItems: 'center',
                backgroundColor: colors.primarySoft,
                borderRadius: 14,
                paddingHorizontal: 12,
                paddingVertical: 6,
              }}
            >
              <Ionicons name="moon-outline" size={14} color={colors.primary} />
              <Text style={{ color: colors.primary, fontWeight: '600', fontSize: 12, marginLeft: 6 }}>Evening summary</Text>
            </TouchableOpacity>
          </View>
        )}

        {(listening || voiceHint) && (
          <View
            style={{
              flexDirection: 'row',
              alignItems: 'center',
              justifyContent: 'center',
              paddingHorizontal: 16,
              paddingTop: 6,
              backgroundColor: colors.surface,
              borderTopWidth: 1,
              borderTopColor: colors.border,
            }}
          >
            {listening && (
              <View style={{ width: 8, height: 8, borderRadius: 4, backgroundColor: colors.danger, marginRight: 6 }} />
            )}
            <Text style={{ color: listening ? colors.textMuted : colors.danger, fontSize: 12 }}>
              {listening ? 'Listening… tap the mic to stop' : voiceHint}
            </Text>
          </View>
        )}

        <View
          style={{
            flexDirection: 'row',
            alignItems: 'flex-end',
            paddingHorizontal: 12,
            paddingTop: 8,
            paddingBottom: Math.max(insets.bottom, 10),
            backgroundColor: colors.surface,
            borderTopWidth: listening || voiceHint ? 0 : 1,
            borderTopColor: colors.border,
          }}
        >
          <TextInput
            value={input}
            onChangeText={setInput}
            placeholder="Ask Elvyn anything…"
            placeholderTextColor={colors.textMuted}
            multiline
            maxLength={1000}
            editable={!restoring}
            style={{
              flex: 1,
              minHeight: 44,
              maxHeight: 120,
              color: colors.text,
              backgroundColor: colors.background,
              borderWidth: 1,
              borderColor: colors.border,
              borderRadius: 22,
              paddingHorizontal: 16,
              paddingTop: 12,
              paddingBottom: 12,
              marginRight: 8,
              fontSize: 15,
            }}
          />
          <TouchableOpacity
            onPress={() => void toggleVoice()}
            disabled={restoring}
            accessibilityRole="button"
            accessibilityLabel={listening ? 'Stop listening' : 'Dictate message'}
            style={{
              width: 44,
              height: 44,
              borderRadius: 22,
              alignItems: 'center',
              justifyContent: 'center',
              marginRight: 8,
              backgroundColor: listening ? colors.danger : colors.primarySoft,
            }}
          >
            <Ionicons name={listening ? 'stop' : 'mic-outline'} size={22} color={listening ? '#fff' : colors.primary} />
          </TouchableOpacity>
          <TouchableOpacity
            onPress={() => void send(input)}
            disabled={!canSend}
            accessibilityRole="button"
            accessibilityLabel="Send message"
            style={{
              width: 44,
              height: 44,
              borderRadius: 22,
              alignItems: 'center',
              justifyContent: 'center',
              backgroundColor: canSend ? colors.primary : colors.border,
            }}
          >
            <Ionicons name="arrow-up" size={22} color="#fff" />
          </TouchableOpacity>
        </View>
      </KeyboardAvoidingView>

      <HistorySheet
        visible={historyVisible}
        conversations={conversations}
        activeId={conversationId}
        loading={loadingHistory}
        error={historyError}
        onClose={() => setHistoryVisible(false)}
        onSelect={(id) => void selectConversation(id)}
        onNewChat={() => void newChat()}
        onRetry={() => void loadHistory()}
      />

    </View>
  );
}
