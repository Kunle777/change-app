import { isNearBottom, NEAR_BOTTOM_THRESHOLD, shouldAutoScroll } from './chatScroll';

describe('isNearBottom', () => {
  it('is true when the end of the list is visible', () => {
    expect(isNearBottom({ layoutHeight: 600, offsetY: 400, contentHeight: 1000 })).toBe(true);
    expect(isNearBottom({ layoutHeight: 600, offsetY: 1000, contentHeight: 1000 })).toBe(true);
  });

  it('is false when reading older messages', () => {
    expect(isNearBottom({ layoutHeight: 600, offsetY: 100, contentHeight: 1000 })).toBe(false);
    expect(isNearBottom({ layoutHeight: 600, offsetY: 0, contentHeight: 1000 })).toBe(false);
  });

  it('treats the threshold edge as at-bottom', () => {
    // Exactly at the boundary: 600 + 280 = 1000 - 120.
    expect(isNearBottom({ layoutHeight: 600, offsetY: 280, contentHeight: 1000 })).toBe(true);
    expect(isNearBottom({ layoutHeight: 600, offsetY: 279, contentHeight: 1000 })).toBe(false);
  });

  it('treats a fully visible list as at-bottom', () => {
    expect(isNearBottom({ layoutHeight: 600, offsetY: 0, contentHeight: 400 })).toBe(true);
    expect(isNearBottom({ layoutHeight: 600, offsetY: 0, contentHeight: 600 })).toBe(true);
  });

  it('defaults degenerate geometry to at-bottom instead of stranding the reader', () => {
    expect(isNearBottom({ layoutHeight: 0, offsetY: 0, contentHeight: 0 })).toBe(true);
    expect(isNearBottom({ layoutHeight: NaN, offsetY: 0, contentHeight: 1000 })).toBe(true);
    expect(isNearBottom({ layoutHeight: 600, offsetY: NaN, contentHeight: 1000 })).toBe(true);
    expect(isNearBottom({ layoutHeight: 600, offsetY: -50, contentHeight: 1000 })).toBe(false);
  });

  it('honors a custom threshold', () => {
    expect(
      isNearBottom({ layoutHeight: 600, offsetY: 300, contentHeight: 1000, threshold: 200 }),
    ).toBe(true);
    expect(
      isNearBottom({ layoutHeight: 600, offsetY: 100, contentHeight: 1000, threshold: 200 }),
    ).toBe(false);
  });

  it('keeps a sane default threshold', () => {
    expect(NEAR_BOTTOM_THRESHOLD).toBeGreaterThanOrEqual(60);
    expect(NEAR_BOTTOM_THRESHOLD).toBeLessThanOrEqual(240);
  });
});

describe('shouldAutoScroll', () => {
  it('scrolls for explicit opens even when away from the bottom', () => {
    expect(shouldAutoScroll({ atBottom: false, force: true })).toBe(true);
    expect(shouldAutoScroll({ atBottom: true, force: true })).toBe(true);
  });

  it('scrolls for live arrivals only while pinned to the bottom', () => {
    expect(shouldAutoScroll({ atBottom: true })).toBe(true);
    expect(shouldAutoScroll({ atBottom: true, force: false })).toBe(true);
    expect(shouldAutoScroll({ atBottom: false })).toBe(false);
    expect(shouldAutoScroll({ atBottom: false, force: false })).toBe(false);
  });
});
