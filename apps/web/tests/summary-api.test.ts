import assert from "node:assert/strict";
import { test } from "node:test";
import {
  actionable,
  readApproval,
  readSummaryStatus,
  scopeMatches,
  usageCounts,
} from "../src/summary-api.ts";

const scope = {
  approval: "a".repeat(32),
  stage: "direct",
  chunk: null,
  model: "gpt-6-luna",
  effort: "medium",
  speed: "standard",
  bytes: 6207,
  raw_segments: 1,
};

test("request disclosure matches the returned scope and current exact stage", () => {
  const approved = readApproval(scope, "gpt-6-luna", "medium");
  assert.equal(
    scopeMatches({ enabled: true, next: "direct", chunk: null }, approved),
    true,
  );
  assert.equal(
    scopeMatches({ enabled: false, next: "direct", chunk: null }, approved),
    false,
  );
  assert.equal(
    scopeMatches({ enabled: true, next: "map", chunk: "c001" }, approved),
    false,
  );
  assert.equal(actionable("review_attempt"), false);
  for (const bad of [
    { ...scope, effort: "high" },
    { ...scope, stage: "reduce" },
    { ...scope, stage: "map" },
    { ...scope, speed: "fast" },
    { ...scope, maps: {} },
    { ...scope, stage: "map", chunk: "c001", raw_segments: {} },
  ]) {
    assert.throws(() => readApproval(bad, "gpt-6-luna", "medium"));
  }
  assert.equal(
    readApproval(
      { ...scope, stage: "map", chunk: "c001", raw_segments: undefined },
      "gpt-6-luna",
      "medium",
    ).chunk,
    "c001",
  );
  assert.equal(
    readApproval({ ...scope, stage: "reduce", maps: 3 }, "gpt-6-luna", "medium")
      .maps,
    3,
  );
});

test("bad status refuses actions but damaged receipt does not hide a valid note", () => {
  assert.throws(() => readSummaryStatus({ next: 42, enabled: true }));
  assert.throws(() => readSummaryStatus({ next: "direct", enabled: true }));
  assert.throws(() =>
    readSummaryStatus({
      next: "map",
      enabled: true,
      chunk: "c001",
      validated_maps: 9,
      total_chunks: 2,
    }),
  );
  const saved = readSummaryStatus({
    next: "export",
    enabled: false,
    usage: { stage: "map", state: "started", requested_model: {} },
  });
  assert.equal(saved.next, "export");
  assert.deepEqual(saved.usage, { state: "unavailable" });
});

test("usage treats unavailable differently from zero and keeps exact decimal counts", () => {
  assert.equal(usageCounts(null), null);
  assert.equal(
    usageCounts({ input: "bad", cached_input: "0", output: "1", total: "2" }),
    null,
  );
  assert.match(
    usageCounts({
      input: "9007199254740993",
      cached_input: "0",
      output: "1",
      total: "9007199254740994",
    }) ?? "",
    /9,007,199,254,740,994.*9,007,199,254,740,993.*快取命中 0/,
  );
});
