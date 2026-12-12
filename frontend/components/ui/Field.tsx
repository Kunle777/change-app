import { Text, TextInput, View } from 'react-native';
import type { TextInputProps } from 'react-native';
import { useColors } from '../../theme/colors';
import { radii, spacing } from '../../theme/spacing';

interface FieldProps extends TextInputProps {
  label: string;
  error?: string | null;
  hint?: string;
}

/**
 * Labelled text field with inline error and hint slots. Errors render as
 * accessible alerts; screens keep ownership of validation logic.
 */
export default function Field({ label, error, hint, style, ...props }: FieldProps) {
  const colors = useColors();
  return (
    <View>
      <Text
        maxFontSizeMultiplier={1.2}
        style={{ color: colors.text, fontWeight: '600', fontSize: 14, marginBottom: spacing.sm }}
      >
        {label}
      </Text>
      <TextInput
        {...props}
        placeholderTextColor={props.placeholderTextColor ?? colors.textMuted}
        style={[
          {
            backgroundColor: colors.surface,
            borderColor: error ? colors.danger : colors.border,
            borderWidth: 1,
            borderRadius: radii.md,
            paddingHorizontal: spacing.lg,
            paddingVertical: spacing.md,
            minHeight: 52,
            color: colors.text,
            fontSize: 15,
          },
          style,
        ]}
      />
      {error ? (
        <Text
          accessibilityRole="alert"
          maxFontSizeMultiplier={1.3}
          style={{ color: colors.danger, fontSize: 13, marginTop: spacing.xs }}
        >
          {error}
        </Text>
      ) : hint ? (
        <Text
          maxFontSizeMultiplier={1.3}
          style={{ color: colors.textMuted, fontSize: 12, marginTop: spacing.xs }}
        >
          {hint}
        </Text>
      ) : null}
    </View>
  );
}
