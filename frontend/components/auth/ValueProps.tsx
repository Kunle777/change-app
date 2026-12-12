import { Text, View } from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import type { ComponentProps } from 'react';
import { useColors } from '../../theme/colors';

const ROWS: Array<{ icon: ComponentProps<typeof Ionicons>['name']; text: string }> = [
  { icon: 'today-outline', text: 'Start each day knowing exactly what matters' },
  { icon: 'chatbubble-ellipses-outline', text: 'An AI coach that remembers your progress' },
  { icon: 'shield-checkmark-outline', text: 'Private by default — AI only with your consent' },
];

/** Compact product introduction for first-run screens. */
export default function ValueProps() {
  const colors = useColors();
  return (
    <View style={{ marginBottom: 20, gap: 10 }}>
      {ROWS.map((row) => (
        <View key={row.text} style={{ flexDirection: 'row', alignItems: 'center' }}>
          <View
            style={{
              width: 30,
              height: 30,
              borderRadius: 15,
              backgroundColor: colors.primarySoft,
              alignItems: 'center',
              justifyContent: 'center',
              marginRight: 10,
            }}
          >
            <Ionicons name={row.icon} size={16} color={colors.primary} />
          </View>
          <Text style={{ color: colors.text, fontSize: 13, lineHeight: 18, flex: 1 }}>
            {row.text}
          </Text>
        </View>
      ))}
    </View>
  );
}
