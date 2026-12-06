/**
 * Which tool made each brand-new label id that is still only in the pending
 * buffer, so Save can register it as Proposed (`new_label_origins` on the
 * label-ids PUT) instead of as a hand-drawn Edited label.
 *
 * Entries are recorded per undo step, keyed by the `SliceHistory` clock of
 * that step. Undoing the step takes its ids out; redoing puts them back. An id
 * freed by Undo and then reused by a hand stroke therefore stays manual, since
 * only a redo of the tool's own step could bring its origin back.
 */

export type ToolLabelOrigin = "ai" | "tracking" | "split" | "watershed";

interface LedgerStep {
  clock: number;
  adds: [number, ToolLabelOrigin][];
  removes: number[];
  applied: boolean;
}

export class LabelOriginLedger {
  private base = new Map<number, ToolLabelOrigin>();
  private steps: LedgerStep[] = [];

  /** Record what one history step did: new ids it created (`adds`) and tool
   * ids it took away again (`removes`, e.g. Track Reject). */
  record(
    clock: number,
    adds: Iterable<[number, ToolLabelOrigin]>,
    removes: Iterable<number> = [],
  ) {
    const step = { clock, adds: [...adds], removes: [...removes], applied: true };
    if (step.adds.length === 0 && step.removes.length === 0) return;
    this.steps = this.steps.filter((existing) => existing.clock !== clock);
    this.steps.push(step);
  }

  undo(clock: number) {
    for (const step of this.steps) if (step.clock === clock) step.applied = false;
  }

  redo(clock: number) {
    for (const step of this.steps) if (step.clock === clock) step.applied = true;
  }

  /** Current `{id: origin}` for ids made by tools and not undone or removed. */
  active(): Map<number, ToolLabelOrigin> {
    const out = new Map(this.base);
    const ordered = [...this.steps].sort((a, b) => a.clock - b.clock);
    for (const step of ordered) {
      if (!step.applied) continue;
      for (const [id, origin] of step.adds) if (!out.has(id)) out.set(id, origin);
      for (const id of step.removes) out.delete(id);
    }
    return out;
  }

  /** The undo history was cleared (clocks restart): keep today's state only. */
  collapse() {
    this.base = this.active();
    this.steps = [];
  }

  /** Saved ids are known to the server now; never send them again. */
  forget(ids: Iterable<number>) {
    const drop = new Set(ids);
    if (drop.size === 0) return;
    for (const id of drop) this.base.delete(id);
    for (const step of this.steps) {
      step.adds = step.adds.filter(([id]) => !drop.has(id));
    }
  }

  clear() {
    this.base.clear();
    this.steps = [];
  }
}

/** The subset of `origins` whose ids are on `plane`, or `undefined` if none. */
export function originsPresentIn(
  origins: Map<number, ToolLabelOrigin>,
  plane: ArrayLike<number>,
): Record<number, ToolLabelOrigin> | undefined {
  if (origins.size === 0) return undefined;
  const wanted = new Set(origins.keys());
  const found: Record<number, ToolLabelOrigin> = {};
  let any = false;
  for (let i = 0; i < plane.length && wanted.size > 0; i++) {
    const id = plane[i];
    if (wanted.has(id)) {
      found[id] = origins.get(id)!;
      wanted.delete(id);
      any = true;
    }
  }
  return any ? found : undefined;
}
