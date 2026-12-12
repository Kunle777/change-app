/**
 * Session-bound transcript assembly. Continuous recognition emits many
 * interim updates plus one final per spoken segment; this keeps every
 * finalised segment in order, shows the live interim tail, and drops
 * repeated deliveries of the same final. Pure logic, no timers: session
 * lifetime and stop-collection windows live in DictationSession and the
 * conversation controller, which both build on this class.
 */
export class TranscriptAccumulator {
  private finals: string[] = [];
  private live = '';

  /** Latest interim text; replaces the previous tail, never the finals. */
  onInterim(text: string): void {
    this.live = text.trim();
  }

  /**
   * One finalised segment. Empty and consecutively-duplicate finals are
   * ignored; anything new is appended and clears the interim tail.
   */
  onFinal(text: string): void {
    const clean = text.trim();
    if (!clean) return;
    if (this.finals.length > 0 && this.finals[this.finals.length - 1] === clean) return;
    this.finals.push(clean);
    this.live = '';
  }

  /** Complete text: finalised segments plus the live tail, in order. */
  getText(): string {
    return [...this.finals, ...(this.live ? [this.live] : [])].join(' ');
  }

  /** Finalised segments only, for turn-taking decisions. */
  getFinals(): string[] {
    return [...this.finals];
  }

  hasFinals(): boolean {
    return this.finals.length > 0;
  }

  reset(): void {
    this.finals = [];
    this.live = '';
  }
}
