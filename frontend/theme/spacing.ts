/** ELVYN spacing, radii, and touch-target scale (dp). */
export const spacing = {
  xs: 4,
  sm: 8,
  md: 12,
  lg: 16,
  xl: 20,
  xxl: 24,
  xxxl: 32,
} as const;

export const radii = {
  sm: 8,
  md: 12,
  lg: 16,
  xl: 20,
  pill: 999,
} as const;

/** Minimum accessible touch target (dp). */
export const minTouchTarget = 44;

/** Shared card chrome. */
export const card = {
  borderRadius: radii.lg,
  borderWidth: 1,
} as const;
