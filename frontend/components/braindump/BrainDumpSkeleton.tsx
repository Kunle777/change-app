import { useEffect, useRef } from 'react';
import { Animated, Easing, View } from 'react-native';
import { useColors } from '../../theme/colors';

/**
 * Placeholder matching the BrainDumpCard layout: icon tile, two text lines,
 * timestamp, and the footer row. A slow, subtle opacity breath keeps it
 * alive without a shimmer gradient or new dependencies.
 */
export default function BrainDumpSkeleton() {
  const colors = useColors();
  const breath = useRef(new Animated.Value(1)).current;

  useEffect(() => {
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(breath, { toValue: 0.55, duration: 900, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
        Animated.timing(breath, { toValue: 1, duration: 900, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [breath]);

  const bar = { backgroundColor: colors.border, borderRadius: 6 };

  return (
    <Animated.View
      accessibilityRole="progressbar"
      accessibilityLabel="Loading brain dumps"
      style={{
        opacity: breath,
        backgroundColor: colors.surface,
        borderRadius: 16,
        borderWidth: 1,
        borderColor: colors.border,
        padding: 12,
        marginBottom: 12,
      }}
    >
      <View style={{ flexDirection: 'row', alignItems: 'flex-start' }}>
        <View
          style={{
            width: 40,
            height: 40,
            borderRadius: 12,
            backgroundColor: colors.primarySoft,
            marginRight: 10,
          }}
        />
        <View style={{ flex: 1, minWidth: 0 }}>
          <View style={[{ height: 14, marginTop: 2 }, bar]} />
          <View style={[{ height: 14, marginTop: 6, marginRight: 48 }, bar]} />
          <View style={[{ height: 11, marginTop: 8, marginRight: 120 }, bar]} />
        </View>
      </View>
      <View style={{ flexDirection: 'row', justifyContent: 'flex-end', alignItems: 'center', marginTop: 4 }}>
        <View style={[{ width: 90, height: 30, borderRadius: 10 }, bar]} />
        <View style={[{ width: 44, height: 44, borderRadius: 22, marginLeft: 4 }, bar]} />
      </View>
    </Animated.View>
  );
}
