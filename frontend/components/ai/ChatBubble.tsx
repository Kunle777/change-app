import { memo } from 'react';
import { ActivityIndicator, Text, TouchableOpacity, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import ElvynMascot from '../ElvynMascot';
import FormattedText from './FormattedText';
import MemorySources from './MemorySources';
import PendingActionCard from './PendingActionCard';
import type { ChatMessage } from './chatTypes';
import { cardSummaryFallback } from '../../utils/chatMessages';
import { sanitizeChatText } from '../../utils/chatSafety';
import { useColors } from '../../theme/colors';

type Props = {
  message: ChatMessage;
  showAvatar: boolean;
  busy: boolean;
  speechState: 'idle' | 'loading' | 'speaking';
  onConfirm: (message: ChatMessage) => void;
  onReject: (message: ChatMessage) => void;
  onRetry: (message: ChatMessage) => void;
  onSpeechToggle: (message: ChatMessage) => void;
};

function ChatBubble({ message, showAvatar, busy, speechState, onConfirm, onReject, onRetry, onSpeechToggle }: Props) {
  const colors = useColors();
  const isUser = message.role === 'user';
  // P0-B last line of defense: tool-shaped assistant text never renders,
  // live or restored. User messages echo verbatim.
  const displayText = isUser ? message.text : sanitizeChatText(message.text);

  if (isUser) {
    return (
      <View style={{ alignSelf: 'flex-end', maxWidth: '84%', marginBottom: 10 }}>
        <View
          style={{
            backgroundColor: colors.primary,
            borderRadius: 18,
            borderBottomRightRadius: 6,
            paddingHorizontal: 14,
            paddingVertical: 10,
          }}
        >
          <Text style={{ color: '#FFFFFF', fontSize: 15, lineHeight: 21 }}>{message.text}</Text>
        </View>
        <Text style={{ color: colors.textMuted, fontSize: 11, marginTop: 3, alignSelf: 'flex-end' }}>
          {message.timestamp}
        </Text>
      </View>
    );
  }

  return (
    <View style={{ flexDirection: 'row', alignItems: 'flex-end', marginBottom: 10, maxWidth: '92%' }}>
      <View style={{ width: 34, marginRight: 8, alignItems: 'center' }}>
        {showAvatar && <ElvynMascot variant="supportive" size={30} />}
      </View>
      <View style={{ flexShrink: 1 }}>
        <View
          style={{
            backgroundColor: colors.surface,
            borderWidth: 1,
            borderColor: colors.border,
            borderRadius: 18,
            borderBottomLeftRadius: 6,
            paddingHorizontal: 14,
            paddingVertical: 11,
          }}
        >
          <FormattedText text={displayText} color={colors.text} bulletColor={colors.primary} />
          <MemorySources sources={message.sources} />
          {message.pendingActionId ? (
            <PendingActionCard
              summary={
                message.pendingActionSummary
                ?? cardSummaryFallback(message.pendingActionStatus)
              }
              status={message.pendingActionStatus}
              busy={busy}
              onConfirm={() => onConfirm(message)}
              onReject={() => onReject(message)}
            />
          ) : null}
          {message.failed && message.retryText ? (
            <TouchableOpacity
              onPress={() => onRetry(message)}
              disabled={busy}
              accessibilityRole="button"
              style={{
                alignSelf: 'flex-start',
                marginTop: 10,
                backgroundColor: colors.primarySoft,
                borderRadius: 12,
                paddingHorizontal: 14,
                paddingVertical: 8,
              }}
            >
              <Text style={{ color: colors.primary, fontWeight: '700' }}>Try again</Text>
            </TouchableOpacity>
          ) : null}
        </View>
        <View style={{ flexDirection: 'row', alignItems: 'center', marginTop: 3 }}>
          <Text style={{ color: colors.textMuted, fontSize: 11 }}>{message.timestamp}</Text>
          {!message.failed && displayText.trim() ? (
            <TouchableOpacity
              onPress={() => onSpeechToggle({ ...message, text: displayText })}
              accessibilityRole="button"
              accessibilityLabel={speechState === 'idle' ? 'Read aloud' : 'Stop reading aloud'}
              hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}
              style={{
                marginLeft: 8,
                width: 28,
                height: 28,
                borderRadius: 14,
                alignItems: 'center',
                justifyContent: 'center',
                backgroundColor: colors.primarySoft,
              }}
            >
              {speechState === 'loading' ? (
                <ActivityIndicator size="small" color={colors.primary} />
              ) : (
                <Ionicons
                  name={speechState === 'speaking' ? 'stop' : 'volume-high-outline'}
                  size={15}
                  color={colors.primary}
                />
              )}
            </TouchableOpacity>
          ) : null}
        </View>
      </View>
    </View>
  );
}

// Memoized: the list re-renders on every keystroke, and rows must only
// update when their own message or state actually changes. The screen
// passes stable callbacks so this comparison holds.
export default memo(ChatBubble);
