import { useEffect, useRef, useState } from 'react';
import { Animated, Easing, View } from 'react-native';
import { useColors } from '../../theme/colors';

/**
 * Thin top-edge refresh line. Always occupies the same 3pt strip so content
 * never shifts; a segment slides across while active and the line fades in
 * and out. Pure Animated API, no dependencies.
 */
export default function TopRefreshBar({ active }: { active: boolean }) {
  const colors = useColors();
  const [width, setWidth] = useState(0);
  const opacity = useRef(new Animated.Value(0)).current;
  const slide = useRef(new Animated.Value(0)).current;

  useEffect(() => {
    const fade = Animated.timing(opacity, {
      toValue: active ? 1 : 0,
      duration: active ? 150 : 200,
      useNativeDriver: true,
    });
    fade.start();
    return () => fade.stop();
  }, [active, opacity]);

  useEffect(() => {
    if (!active || width <= 0) return;
    const segment = width * 0.4;
    slide.setValue(-segment);
    const sweep = Animated.loop(
      Animated.timing(slide, {
        toValue: width,
        duration: 1100,
        easing: Easing.inOut(Easing.ease),
        useNativeDriver: true,
      }),
    );
    sweep.start();
    return () => sweep.stop();
  }, [active, width, slide]);

  return (
    <View
      pointerEvents="none"
      onLayout={(event) => setWidth(event.nativeEvent.layout.width)}
      accessibilityRole="progressbar"
      accessibilityState={{ busy: active }}
      accessibilityLabel={active ? 'Refreshing' : undefined}
      style={{ height: 3, overflow: 'hidden' }}
    >
      <Animated.View
        style={{
          height: 3,
          width: '40%',
          borderRadius: 999,
          backgroundColor: colors.primary,
          opacity,
          transform: [{ translateX: slide }],
        }}
      />
    </View>
  );
}
