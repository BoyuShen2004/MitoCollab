import { describe, expect, it } from "vitest";
import { LabelOriginLedger, originsPresentIn } from "./labelOriginLedger";

describe("LabelOriginLedger", () => {
  it("records tool origins per history step", () => {
    const ledger = new LabelOriginLedger();
    ledger.record(1, [[9, "split"], [10, "split"]]);
    ledger.record(2, [[11, "ai"]]);
    expect(Object.fromEntries(ledger.active())).toEqual({ 9: "split", 10: "split", 11: "ai" });
  });

  it("undo drops a step's ids and redo restores them", () => {
    const ledger = new LabelOriginLedger();
    ledger.record(1, [[9, "watershed"]]);
    ledger.record(2, [[11, "ai"]]);
    ledger.undo(2);
    expect(Object.fromEntries(ledger.active())).toEqual({ 9: "watershed" });
    ledger.redo(2);
    expect(Object.fromEntries(ledger.active())).toEqual({ 9: "watershed", 11: "ai" });
  });

  it("an id freed by undo and reused by hand is not a tool id", () => {
    const ledger = new LabelOriginLedger();
    ledger.record(1, [[9, "split"]]);
    ledger.undo(1);
    // Hand-drawn 9 records nothing; only a redo of step 1 could bring it back.
    expect(ledger.active().has(9)).toBe(false);
  });

  it("a removal step (Track Reject) drops the ids and is itself undoable", () => {
    const ledger = new LabelOriginLedger();
    ledger.record(1, [[9, "tracking"]]);
    ledger.record(2, [], [9]);
    expect(ledger.active().has(9)).toBe(false);
    ledger.undo(2);
    expect(ledger.active().get(9)).toBe("tracking");
  });

  it("the first tool to create an id keeps it", () => {
    const ledger = new LabelOriginLedger();
    ledger.record(1, [[9, "ai"]]);
    ledger.record(2, [[9, "split"]]);
    expect(ledger.active().get(9)).toBe("ai");
  });

  it("collapse keeps the current state when the undo history is cleared", () => {
    const ledger = new LabelOriginLedger();
    ledger.record(1, [[9, "split"]]);
    ledger.record(2, [[11, "ai"]]);
    ledger.undo(2);
    ledger.collapse();
    // Clocks restart after a history reset; an old clock must not resurrect 11.
    ledger.redo(2);
    expect(Object.fromEntries(ledger.active())).toEqual({ 9: "split" });
  });

  it("forget drops saved ids everywhere", () => {
    const ledger = new LabelOriginLedger();
    ledger.record(1, [[9, "split"], [10, "split"]]);
    ledger.forget([9]);
    expect(Object.fromEntries(ledger.active())).toEqual({ 10: "split" });
    ledger.undo(1);
    ledger.redo(1);
    expect(Object.fromEntries(ledger.active())).toEqual({ 10: "split" });
  });

  it("clear forgets everything", () => {
    const ledger = new LabelOriginLedger();
    ledger.record(1, [[9, "split"]]);
    ledger.clear();
    expect(ledger.active().size).toBe(0);
  });
});

describe("originsPresentIn", () => {
  it("keeps only ids that are on the plane being written", () => {
    const origins = new Map([[9, "split" as const], [11, "ai" as const]]);
    expect(originsPresentIn(origins, Int32Array.from([0, 9, 9, 3]))).toEqual({ 9: "split" });
    expect(originsPresentIn(origins, Int32Array.from([0, 3]))).toBeUndefined();
  });
});
