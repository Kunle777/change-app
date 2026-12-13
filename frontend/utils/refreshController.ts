import { useEffect, useMemo, useState } from 'react';

export interface RefreshController {
  readonly active: boolean;
  subscribe(listener: (active: boolean) => void): () => void;
  /**
   * Runs one refresh. A second call while one is in flight is dropped
   * (resolves null) instead of firing a duplicate request. The active flag
   * clears in a finally, so success, failure, and throw all stop the
   * indicator; unmounted screens simply have no listener left.
   */
  run<T>(task: () => Promise<T>): Promise<T | null>;
}

export function createRefreshController(): RefreshController {
  let active = false;
  const listeners = new Set<(next: boolean) => void>();

  function set(next: boolean) {
    active = next;
    listeners.forEach((listener) => listener(next));
  }

  return {
    get active() {
      return active;
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    async run(task) {
      if (active) return null;
      set(true);
      try {
        return await task();
      } finally {
        set(false);
      }
    },
  };
}

/** Binds a controller's active flag to React state for an indicator. */
export function useRefreshActive(controller: RefreshController): boolean {
  const [active, setActive] = useState(controller.active);
  const stableController = useMemo(() => controller, [controller]);
  useEffect(() => stableController.subscribe(setActive), [stableController]);
  return active;
}
