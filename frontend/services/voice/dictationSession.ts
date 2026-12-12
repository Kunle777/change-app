import { TranscriptAccumulator } from './transcriptAccumulator';

export type DictationEvent =
  | { kind: 'transcript'; text: string; isFinal: boolean }
  | { kind: 'ended' };

export type DictationCallbacks = {
  /** Every text update, interim and final. Screens show this live. */
  onText: (text: string) => void;
  /** One appended final segment, for listeners that track finals. */
  onFinalSegment?: (segment: string) => void;
  /** Session finalized: stopped and collected, timed out, or ended. */
  onSettled?: (text: string) => void;
};

/** Bounded wait for a post-stop final before finalizing without it. */
export const DICTATION_COLLECT_MS = 1500;

/**
 * One user dictation session (mic tap to stop/send), independent of how
 * many engine sessions it takes underneath: restarts reuse the same
 * accumulator, so previously finalised segments survive. Screens keep
 * their own focus/permission/foreign-session guards and feed only owned
 * events here; this class owns assembly, ordering, dedupe, and the
 * stop-collection window. Nothing is ever sent or saved from here —
 * callers move the settled text into an editable input.
 */
export class DictationSession {
  private readonly acc = new TranscriptAccumulator();
  private collectTimer: ReturnType<typeof setTimeout> | null = null;
  private stopArmed = false;
  private settled = false;
  private disposed = false;

  constructor(
    private readonly callbacks: DictationCallbacks,
    private readonly collectMs: number = DICTATION_COLLECT_MS,
  ) {}

  handleEvent(event: DictationEvent): void {
    if (this.disposed || this.settled) return;
    if (event.kind === 'ended') {
      this.finalize();
      return;
    }
    if (!event.text) return;
    if (event.isFinal) {
      const before = this.acc.getFinals().length;
      this.acc.onFinal(event.text);
      if (this.acc.getFinals().length > before) {
        this.callbacks.onFinalSegment?.(event.text.trim());
      }
      this.callbacks.onText(this.acc.getText());
      if (this.stopArmed) this.finalize();
      return;
    }
    this.acc.onInterim(event.text);
    this.callbacks.onText(this.acc.getText());
  }

  /** The user stopped: collect a pending final, briefly, then finalize. */
  stop(): void {
    if (this.disposed || this.settled || this.stopArmed) return;
    this.stopArmed = true;
    this.collectTimer = setTimeout(() => this.finalize(), this.collectMs);
  }

  /** Current assembled text without finalizing. */
  getText(): string {
    return this.acc.getText();
  }

  dispose(): void {
    this.disposed = true;
    if (this.collectTimer) {
      clearTimeout(this.collectTimer);
      this.collectTimer = null;
    }
  }

  private finalize(): void {
    if (this.settled) return;
    this.settled = true;
    if (this.collectTimer) {
      clearTimeout(this.collectTimer);
      this.collectTimer = null;
    }
    this.callbacks.onSettled?.(this.acc.getText());
  }
}
