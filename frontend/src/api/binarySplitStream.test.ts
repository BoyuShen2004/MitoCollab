import { expect, it, vi } from "vitest";
import { previewBinarySplit, type BinarySplitCandidate } from "./viewer";

const input = { label: 12, axis: "z" as const, pending_slices: [], seeds: [] };
const encoder = new TextEncoder();

function previewStream() {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({ start(c) { controller = c; } });
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(stream, {
    headers: { "Content-Type": "application/x-ndjson" },
  })));
  return controller;
}

it("delivers a split before the remaining bytes, preserving UTF-8 and candidate order", async () => {
  const stream = previewStream();
  const candidates: string[] = [];
  const received = previewBinarySplit(2, input, new AbortController().signal,
    (candidate: BinarySplitCandidate) => candidates.push(candidate.name));
  const first = encoder.encode(JSON.stringify({ candidate: { name: "分割 A" } }) + "\n");
  stream.enqueue(first.slice(0, first.indexOf(0xe5) + 1));
  stream.enqueue(first.slice(first.indexOf(0xe5) + 1));
  await vi.waitFor(() => expect(candidates).toEqual(["分割 A"]));
  stream.enqueue(encoder.encode('{"candidate":{"name":"B"}}\n{"done":true}\n'));
  stream.close();
  await received;
  expect(candidates).toEqual(["分割 A", "B"]);
  vi.unstubAllGlobals();
});

it("reports a truncated preview instead of declaring success", async () => {
  const stream = previewStream();
  const received = previewBinarySplit(2, input, new AbortController().signal, vi.fn());
  stream.enqueue(encoder.encode('{"candidate":{"name":"A"}}\n'));
  stream.close();
  await expect(received).rejects.toThrow("interrupted");
  vi.unstubAllGlobals();
});
