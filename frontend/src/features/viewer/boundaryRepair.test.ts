import { expect, it } from "vitest";
import { cropLabels, findRepairs } from "./boundaryRepair";

const width = 31;
const base = new Int32Array(width**2).map((_, i) => i % width < 15 ? 1 : 2);
const allowed = new Uint8Array(base.length).fill(1);
const tip = 15 * width + 15;
const spur = [tip, tip+1, tip+2, tip+width, tip+width+1, tip+width+2];
const damaged = base.slice();
for (const i of spur) damaged[i] = 1;

it("finds both directions of a two-pixel-wide protrusion from either selected ID", () => {
  for (const active of [1, 2]) {
    const proposals = findRepairs(damaged, width, active, allowed, new Set());
    expect(proposals).toHaveLength(1);
    expect(proposals[0]).toMatchObject({from: 1, to: 2});
    expect(new Set(proposals[0].pixels)).toEqual(new Set(spur));
  }
  expect(damaged[tip]).toBe(1);
});
it("leaves a straight contact intact", () => {
  expect(findRepairs(base, width, 1, allowed, new Set())).toEqual([]);
});
it("protects hidden or verified neighbors and ROI-excluded pixels", () => {
  expect(findRepairs(damaged, width, 1, allowed, new Set([2]))).toEqual([]);
  const mask = allowed.slice(); mask[tip]=0;
  expect(findRepairs(damaged, width, 1, mask, new Set()).flatMap(c=>c.pixels)).not.toContain(tip);
});
it("detects a detached island as one candidate without changing unrelated labels", () => {
  const ids = base.slice();
  ids[tip+8]=1; ids[tip+9]=1;
  ids[tip+7*width+8]=3;
  const result = findRepairs(ids, width, 1, allowed, new Set());
  expect(result).toEqual([{from:1,to:2,pixels:[tip+8,tip+9]}]);
});
it("preserves background, the box perimeter and ambiguous three-label intersections", () => {
  const ids = base.slice(); ids[tip+8]=0; ids[23]=1;
  expect(findRepairs(ids,width,2,allowed,new Set())).toEqual([]);
  const junction = new Int32Array(9).fill(3); junction.set([2,1,2],3);
  expect(findRepairs(junction,3,1,new Uint8Array(9).fill(1),new Set())).toEqual([]);
});
it("extracts an inclusive box from the current plane", () => {
  expect([...cropLabels(base,width,{x0:14,x1:16,y0:1,y1:2})]).toEqual([1,2,2,1,2,2]);
});
