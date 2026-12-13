/**
 * Pure scroll-position helpers for the chat list. Kept dependency-free so
 * the auto-scroll contract is unit-testable without rendering anything.
 */

/** How close to the bottom (px) still counts as "reading the latest". */
export const NEAR_BOTTOM_THRESHOLD = 120;

function safeNumber(value: number): number {
  return Number.isFinite(value) && value > 0 ? value : 0;
}

/**
 * True when the list is pinned near its end. Unknown or degenerate geometry
 * defaults to true (auto-scroll), preserving the old behavior instead of
 * stranding the user mid-history.
 */
export function isNearBottom(args: {
  layoutHeight: number;
  offsetY: number;
  contentHeight: number;
  threshold?: number;
}): boolean {
  const layoutHeight = safeNumber(args.layoutHeight);
  const contentHeight = safeNumber(args.contentHeight);
  const threshold = args.threshold ?? NEAR_BOTTOM_THRESHOLD;
  // Unknown geometry (including an unreadable offset) auto-scrolls: the old
  // behavior, instead of stranding the reader mid-history.
  if (contentHeight === 0 || layoutHeight === 0 || !Number.isFinite(args.offsetY)) return true;
  const offsetY = Math.max(0, args.offsetY);
  if (contentHeight <= layoutHeight) return true;
  return layoutHeight + offsetY >= contentHeight - threshold;
}

/**
 * Auto-scroll only when the reader is already at the bottom, or when the
 * jump was explicitly requested (opening or restoring a conversation).
 * Live arrivals while reading older messages must never yank the list.
 */
export function shouldAutoScroll(args: { atBottom: boolean; force?: boolean }): boolean {
  return args.force === true || args.atBottom;
}
