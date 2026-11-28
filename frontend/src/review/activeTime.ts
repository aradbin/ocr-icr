/**
 * Active handling time (Phase 1 plan §5.14): from showing the crop to submitting, without idle
 * periods. Every key press or pointer event is a sign of activity; a gap longer than 60 s between
 * two of them counts as idle and is left out entirely.
 */
export const IDLE_MS = 60_000;

export class ActiveTimer {
  private last: number;
  private total = 0;

  constructor(private readonly now: () => number = () => performance.now()) {
    this.last = now();
  }

  touch(): void {
    const at = this.now();
    const gap = at - this.last;
    if (gap > 0 && gap <= IDLE_MS) {
      this.total += gap;
    }
    this.last = at;
  }

  /** Active milliseconds so far, counting up to now. */
  elapsed(): number {
    this.touch();
    return Math.round(this.total);
  }
}
