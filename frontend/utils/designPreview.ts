import { Platform } from 'react-native';

const DESIGN_PREVIEW_KEY = 'elvyn_design_preview';

/**
 * Web-only design preview: lets someone look through the real screens with
 * local fixture data and zero network. Never active on native builds, and
 * the flag alone does nothing there even if somehow set.
 */
export function isDesignPreviewCapable(): boolean {
  return Platform.OS === 'web';
}

function readFlag(): boolean {
  try {
    if (typeof globalThis.localStorage !== 'undefined') {
      if (globalThis.localStorage.getItem(DESIGN_PREVIEW_KEY) === '1') return true;
    }
    // Direct links (?design=1) enable the preview without touching Login.
    const search = globalThis.location?.search ?? '';
    if (search.includes('design=1')) {
      try {
        globalThis.localStorage?.setItem(DESIGN_PREVIEW_KEY, '1');
      } catch {
        // Private browsing: still honour it for this load.
      }
      return true;
    }
  } catch {
    // No DOM (tests, SSR): never in preview.
  }
  return false;
}

let cached: boolean | null = null;

export function isDesignPreview(): boolean {
  if (!isDesignPreviewCapable()) return false;
  cached ??= readFlag();
  return cached;
}

export function setDesignPreview(on: boolean): void {
  cached = on && isDesignPreviewCapable();
  try {
    if (on && isDesignPreviewCapable()) {
      globalThis.localStorage?.setItem(DESIGN_PREVIEW_KEY, '1');
    } else {
      globalThis.localStorage?.removeItem(DESIGN_PREVIEW_KEY);
    }
  } catch {
    // Private browsing: the in-memory value still applies this load.
  }
}


