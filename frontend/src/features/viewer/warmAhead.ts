import type { Axis } from "../../api/viewer";

/**
 * SAM 2 feature warming for the annotation canvas.
 *
 * Each warm request occupies a server request thread and may run the image
 * encoder; aborting the browser fetch does not stop that server work. The old
 * client fired current ±1 in parallel on every settle, so scrubbing with an AI
 * tool active could fill the server's few request threads with speculative
 * encodes. {@link WarmScheduler} keeps at most one warm per page in flight,
 * always serves the newest settled slice, and pre-warms only the neighbour in
 * the direction of travel.
 */
export type WarmDirection = 1 | -1;

export interface WarmAheadPlan {
  direction: WarmDirection;
  /** The neighbour to warm next, or null at the volume edge. */
  ahead: number | null;
}

export function planWarmAhead(
  previousIndex: number | null,
  index: number,
  axisLen: number,
  direction: WarmDirection,
): WarmAheadPlan {
  const nextDirection: WarmDirection =
    previousIndex === null || previousIndex === index
      ? direction
      : index > previousIndex
        ? 1
        : -1;
  const ahead = index + nextDirection;
  return {
    direction: nextDirection,
    ahead: ahead >= 0 && ahead < axisLen ? ahead : null,
  };
}

export interface WarmTarget {
  taskId: number;
  axis: Axis;
  index: number;
  axisLen: number;
  /** Hover ROI warm (x, y): no neighbour, and it does not move travel history. */
  point?: [number, number];
}

export type WarmFn = (
  taskId: number,
  axis: Axis,
  index: number,
  signal: AbortSignal,
  point?: [number, number],
) => Promise<unknown>;

interface QueuedWarm {
  target: WarmTarget;
  ahead: number | null;
}

export class WarmScheduler {
  private inFlight = false;
  private pending: QueuedWarm | null = null;
  private disposed = false;
  /** Bumped by cancelPending(); a neighbour only starts if it is unchanged. */
  private generation = 0;
  private historyKey: string | null = null;
  /** Slice of the latest settle request; hover warms for any other are stale. */
  private settledSlice: string | null = null;
  private previousIndex: number | null = null;
  private direction: WarmDirection = 1;
  private readonly controller = new AbortController();

  constructor(private readonly warm: WarmFn) {}

  /** Queue the newest target. Replaces any not-yet-started one. Travel
   * history is updated here, on receipt, so coalesced targets still yield
   * the latest direction. */
  request(target: WarmTarget): void {
    if (this.disposed) return;
    const slice = `${target.taskId}:${target.axis}:${target.index}`;
    if (target.point) {
      // A hover debounced on a slice the annotator has already left.
      if (this.settledSlice !== null && slice !== this.settledSlice) return;
    } else {
      this.settledSlice = slice;
    }
    const ahead = target.point ? null : this.planFor(target).ahead;
    this.pending = { target, ahead };
    if (!this.inFlight) void this.pump();
  }

  /** The current target is no longer wanted (slice moved on, tool off): drop
   * a queued one and skip the in-flight one's neighbour. The in-flight
   * request itself is left to finish so the next never overlaps it. */
  cancelPending(): void {
    this.pending = null;
    this.generation += 1;
  }

  /** Stop for good; the one in-flight request is aborted client-side. */
  dispose(): void {
    this.disposed = true;
    this.pending = null;
    this.generation += 1;
    this.controller.abort();
  }

  get busy(): boolean {
    return this.inFlight;
  }

  private planFor(target: WarmTarget): WarmAheadPlan {
    const key = `${target.taskId}:${target.axis}`;
    if (key !== this.historyKey) {
      this.historyKey = key;
      this.previousIndex = null;
      this.direction = 1;
    }
    const plan = planWarmAhead(this.previousIndex, target.index, target.axisLen, this.direction);
    this.previousIndex = target.index;
    this.direction = plan.direction;
    return plan;
  }

  private async warmOnce(target: WarmTarget, index: number, point?: [number, number]): Promise<void> {
    try {
      await this.warm(target.taskId, target.axis, index, this.controller.signal, point);
    } catch {
      // Best-effort: a failed or aborted warm only means a colder first click.
    }
  }

  private async pump(): Promise<void> {
    this.inFlight = true;
    try {
      while (!this.disposed && this.pending) {
        const job = this.pending;
        this.pending = null;
        const generation = this.generation;
        await this.warmOnce(job.target, job.target.index, job.target.point);
        // Serve a newer target instead, and never warm the neighbour of a
        // target that was cancelled while it ran.
        if (this.disposed || this.pending || job.ahead === null || generation !== this.generation) continue;
        await this.warmOnce(job.target, job.ahead);
      }
    } finally {
      this.inFlight = false;
    }
  }
}
