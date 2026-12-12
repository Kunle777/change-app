import { Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import type { ComponentProps } from 'react';
import { useColors } from '../../theme/colors';
import { spacing } from '../../theme/spacing';
import Button from './Button';

interface EmptyStateProps {
  icon: ComponentProps<typeof Ionicons>['name'];
  title: string;
  message: string;
  actionLabel?: string;
  onAction?: () => void;
  actionLoading?: boolean;
}

/** Centered icon/title/message block with an optional action button. */
export default function EmptyState({
  icon,
  title,
  message,
  actionLabel,
  onAction,
  actionLoading = false,
}: EmptyStateProps) {
  const colors = useColors();
  return (
    <View style={{ alignItems: 'center', paddingHorizontal: spacing.xxl, paddingVertical: spacing.xxxl }}>
      <Ionicons name={icon} size={40} color={colors.textMuted} />
      <Text
        maxFontSizeMultiplier={1.2}
        style={{ color: colors.text, fontWeight: '700', fontSize: 16, marginTop: spacing.md, textAlign: 'center' }}
      >
        {title}
      </Text>
      <Text
        maxFontSizeMultiplier={1.3}
        style={{ color: colors.textMuted, fontSize: 13, marginTop: spacing.xs, textAlign: 'center', lineHeight: 19 }}
      >
        {message}
      </Text>
      {actionLabel && onAction ? (
        <View style={{ marginTop: spacing.lg, minWidth: 200 }}>
          <Button
            label={actionLabel}
            onPress={onAction}
            variant="secondary"
            size="sm"
            loading={actionLoading}
          />
        </View>
      ) : null}
    </View>
  );
}
