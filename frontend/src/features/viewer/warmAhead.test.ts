import { describe, expect, it } from "vitest";
import type { Axis } from "../../api/viewer";
import { planWarmAhead, WarmScheduler, type WarmTarget } from "./warmAhead";

describe("planWarmAhead", () => {
  it("keeps the default direction on the first settle", () => {
    expect(planWarmAhead(null, 10, 100, 1)).toEqual({ direction: 1, ahead: 11 });
  });

  it("follows the direction of travel", () => {
    expect(planWarmAhead(10, 14, 100, 1)).toEqual({ direction: 1, ahead: 15 });
    expect(planWarmAhead(14, 9, 100, 1)).toEqual({ direction: -1, ahead: 8 });
  });

  it("keeps the last direction when re-settling on the same slice", () => {
    expect(planWarmAhead(9, 9, 100, -1)).toEqual({ direction: -1, ahead: 8 });
  });

  it("returns no neighbour at either edge of the axis", () => {
    expect(planWarmAhead(1, 0, 100, 1)).toEqual({ direction: -1, ahead: null });
    expect(planWarmAhead(98, 99, 100, 1)).toEqual({ direction: 1, ahead: null });
    expect(planWarmAhead(null, 0, 1, 1)).toEqual({ direction: 1, ahead: null });
  });
});

interface Call {
  axis: Axis;
  index: number;
  signal: AbortSignal;
  point?: [number, number];
  resolve: () => void;
  reject: (error: Error) => void;
}

function harness() {
  const calls: Call[] = [];
  const scheduler = new WarmScheduler(
    (_taskId, axis, index, signal, point) =>
      new Promise<void>((resolve, reject) => {
        calls.push({ axis, index, signal, point, resolve, reject });
      }),
  );
  const target = (index: number, axis: Axis = "z", taskId = 1): WarmTarget => ({
    taskId,
    axis,
    index,
    axisLen: 100,
  });
  const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
  return { calls, scheduler, target, flush };
}

describe("WarmScheduler", () => {
  it("warms the current slice, then one neighbour in the direction of travel", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(10));
    expect(calls.map((c) => c.index)).toEqual([10]);
    calls[0].resolve();
    await flush();
    expect(calls.map((c) => c.index)).toEqual([10, 11]);
    calls[1].resolve();
    await flush();
    expect(scheduler.busy).toBe(false);
  });

  it("never has more than one request in flight and serves only the newest slice", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(10));
    scheduler.request(target(11));
    scheduler.request(target(12));
    expect(calls).toHaveLength(1);
    calls[0].resolve();
    await flush();
    // 11 was superseded before it started; the stale neighbour of 10 is skipped.
    expect(calls.map((c) => c.index)).toEqual([10, 12]);
    calls[1].resolve();
    await flush();
    expect(calls.map((c) => c.index)).toEqual([10, 12, 13]);
  });

  it("does not abort the in-flight request when the slice moves on", async () => {
    const { calls, scheduler, target } = harness();
    scheduler.request(target(10));
    scheduler.cancelPending();
    scheduler.request(target(20));
    expect(calls).toHaveLength(1);
    expect(calls[0].signal.aborted).toBe(false);
  });

  it("drops a queued target and the cancelled target's neighbour on cancelPending", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(10));
    scheduler.request(target(30));
    scheduler.cancelPending();
    calls[0].resolve();
    await flush();
    // 30 never started and 10's neighbour is not warmed for a cancelled target.
    expect(calls.map((c) => c.index)).toEqual([10]);
    expect(scheduler.busy).toBe(false);
  });

  it("skips the neighbour when the AI tool is turned off mid-flight", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(10));
    scheduler.cancelPending();
    calls[0].resolve();
    await flush();
    expect(calls.map((c) => c.index)).toEqual([10]);
  });

  it("does not warm a stale neighbour while the next slice is still debouncing", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(10));
    // Slice changed: effect cleanup cancels; the new request arrives 100 ms later.
    scheduler.cancelPending();
    calls[0].resolve();
    await flush();
    expect(calls.map((c) => c.index)).toEqual([10]);
    scheduler.request(target(12));
    expect(calls.map((c) => c.index)).toEqual([10, 12]);
  });

  it("keeps the latest travel direction across coalesced targets", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(10));
    scheduler.request(target(30));
    scheduler.request(target(20));
    calls[0].resolve();
    await flush();
    calls[1].resolve();
    await flush();
    // Latest movement was 30 -> 20, so the neighbour is 19, not 21.
    expect(calls.map((c) => c.index)).toEqual([10, 20, 19]);
  });

  it("sends hover ROI warms with their point and no neighbour", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request({ ...target(10), point: [5, 6] });
    expect(calls[0].point).toEqual([5, 6]);
    calls[0].resolve();
    await flush();
    expect(calls).toHaveLength(1);
    // A hover does not count as travel: the next settle keeps the default direction.
    scheduler.request(target(10));
    calls[1].resolve();
    await flush();
    expect(calls.map((c) => c.index)).toEqual([10, 10, 11]);
  });

  it("resets travel history when the axis or task changes", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(50));
    calls[0].resolve();
    await flush();
    calls[1].resolve();
    await flush();
    scheduler.request(target(0, "y"));
    calls[2].resolve();
    await flush();
    expect(calls.map((c) => c.index)).toEqual([50, 51, 0, 1]);
    calls[3].resolve();
    await flush();
    scheduler.request(target(60, "y", 2));
    calls[4].resolve();
    await flush();
    expect(calls[5].index).toBe(61);
  });

  it("ignores a late hover warm for a slice the annotator already left", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(10));
    // Navigate to 20 while 10 is warming; then the old hover timer fires for 10.
    scheduler.cancelPending();
    scheduler.request(target(20));
    scheduler.request({ ...target(10), point: [5, 6] });
    calls[0].resolve();
    await flush();
    expect(calls.map((c) => c.index)).toEqual([10, 20]);
    expect(calls[1].point).toBeUndefined();
    // A hover on the current slice is still honoured.
    scheduler.request({ ...target(20), point: [7, 8] });
    calls[1].resolve();
    await flush();
    expect(calls[2]).toMatchObject({ index: 20, point: [7, 8] });
  });

  it("keeps going after a failed warm", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(10));
    calls[0].reject(new Error("network"));
    await flush();
    expect(calls.map((c) => c.index)).toEqual([10, 11]);
  });

  it("stops and aborts on dispose", async () => {
    const { calls, scheduler, target, flush } = harness();
    scheduler.request(target(10));
    scheduler.request(target(20));
    scheduler.dispose();
    expect(calls[0].signal.aborted).toBe(true);
    calls[0].reject(new Error("aborted"));
    await flush();
    scheduler.request(target(30));
    expect(calls).toHaveLength(1);
  });
});
