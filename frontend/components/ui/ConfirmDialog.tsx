import { Modal, Pressable, Text, View } from 'react-native';
import { useColors } from '../../theme/colors';
import Button from './Button';

interface ConfirmDialogProps {
  visible: boolean;
  title: string;
  message?: string;
  confirmLabel: string;
  cancelLabel?: string;
  /** Danger styling for destructive confirms; default is primary. */
  destructive?: boolean;
  /** Shows a spinner on confirm and locks both actions against re-taps. */
  loading?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * ELVYN-styled confirmation for destructive or consequential in-app
 * actions. Backdrop, hardware back, and Cancel all dismiss while idle;
 * everything locks while the action executes.
 */
export default function ConfirmDialog({
  visible,
  title,
  message,
  confirmLabel,
  cancelLabel = 'Cancel',
  destructive = false,
  loading = false,
  onConfirm,
  onCancel,
}: ConfirmDialogProps) {
  const colors = useColors();

  return (
    <Modal
      visible={visible}
      transparent
      animationType="fade"
      onRequestClose={() => {
        if (!loading) onCancel();
      }}
    >
      <Pressable
        onPress={() => {
          if (!loading) onCancel();
        }}
        accessibilityRole="button"
        accessibilityLabel="Dismiss"
        style={{
          flex: 1,
          justifyContent: 'center',
          paddingHorizontal: 32,
          backgroundColor: colors.overlay,
        }}
      >
        <Pressable
          onPress={(event) => event.stopPropagation()}
          style={{
            backgroundColor: colors.surface,
            borderColor: colors.border,
            borderWidth: 1,
            borderRadius: 16,
            padding: 20,
          }}
        >
          <Text
            accessibilityRole="header"
            maxFontSizeMultiplier={1.2}
            style={{ color: colors.text, fontSize: 17, lineHeight: 22, fontWeight: '700' }}
          >
            {title}
          </Text>
          {message ? (
            <Text
              maxFontSizeMultiplier={1.4}
              style={{ color: colors.textMuted, fontSize: 14, lineHeight: 20, marginTop: 8 }}
            >
              {message}
            </Text>
          ) : null}
          <View style={{ marginTop: 16 }}>
            <Button
              label={confirmLabel}
              variant={destructive ? 'danger' : 'primary'}
              loading={loading}
              onPress={onConfirm}
            />
          </View>
          <View style={{ marginTop: 8 }}>
            <Button
              label={cancelLabel}
              variant="ghost"
              disabled={loading}
              onPress={onCancel}
            />
          </View>
        </Pressable>
      </Pressable>
    </Modal>
  );
}
