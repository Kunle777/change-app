import { ActivityIndicator, Text, TouchableOpacity, View } from 'react-native';
import type { ReactNode } from 'react';
import { Ionicons } from '@expo/vector-icons';
import type { ComponentProps } from 'react';
import { useColors } from '../../theme/colors';
import { minTouchTarget, radii } from '../../theme/spacing';

type Variant = 'primary' | 'secondary' | 'danger' | 'ghost';
type Size = 'md' | 'sm';

interface ButtonProps {
  label: string;
  onPress: () => void;
  variant?: Variant;
  size?: Size;
  loading?: boolean;
  disabled?: boolean;
  icon?: ComponentProps<typeof Ionicons>['name'];
  accessibilityLabel?: string;
  fullWidth?: boolean;
}

/**
 * Shared ELVYN button. Handles loading/disabled states, minimum touch
 * targets, and accessible roles so screens stop hand-rolling buttons.
 */
export default function Button({
  label,
  onPress,
  variant = 'primary',
  size = 'md',
  loading = false,
  disabled = false,
  icon,
  accessibilityLabel,
  fullWidth = true,
}: ButtonProps) {
  const colors = useColors();
  const off = loading || disabled;
  const small = size === 'sm';

  const backgroundColor =
    variant === 'primary'
      ? colors.primary
      : variant === 'danger'
        ? colors.danger
        : variant === 'secondary'
          ? colors.primarySoft
          : 'transparent';
  const textColor =
    variant === 'primary' || variant === 'danger'
      ? '#FFFFFF'
      : variant === 'secondary'
        ? colors.primary
        : colors.text;

  let content: ReactNode;
  if (loading) {
    content = <ActivityIndicator color={textColor} />;
  } else {
    content = (
      <View style={{ flexDirection: 'row', alignItems: 'center', justifyContent: 'center' }}>
        {icon ? (
          <Ionicons name={icon} size={small ? 16 : 18} color={textColor} style={{ marginRight: 8 }} />
        ) : null}
        <Text
          maxFontSizeMultiplier={1.2}
          style={{ color: textColor, fontWeight: '700', fontSize: small ? 13 : 15 }}
        >
          {label}
        </Text>
      </View>
    );
  }

  return (
    <TouchableOpacity
      onPress={onPress}
      disabled={off}
      accessibilityRole="button"
      accessibilityLabel={accessibilityLabel ?? label}
      accessibilityState={{ disabled: off, busy: loading }}
      style={{
        backgroundColor,
        borderRadius: small ? radii.pill : radii.md,
        minHeight: small ? 40 : 52,
        minWidth: minTouchTarget,
        paddingHorizontal: small ? 18 : 16,
        paddingVertical: small ? 10 : 12,
        alignItems: 'center',
        justifyContent: 'center',
        alignSelf: fullWidth ? 'stretch' : 'center',
        opacity: off ? 0.6 : 1,
      }}
    >
      {content}
    </TouchableOpacity>
  );
}
