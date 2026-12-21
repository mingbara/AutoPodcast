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

test("Gateway scope requires the configured model, endpoint and request digest", () => {
  const data = {
    provider: "gateway",
    gateway_live: true,
    model: "approved",
    approval: "a".repeat(32),
    bytes: 150,
    stage: "direct",
    chunk: null,
    endpoint: "https://gateway.example/v1/chat/completions",
    body_sha256: "f".repeat(64),
    response_format: "json_object",
    task_id: "task",
  };
  const batch = {
    ...data,
    stage: "map",
    chunk: "c001",
    episode: {
      language: "zh-TW",
      chunks: ["c001", "c002"],
      transcript_hash: "a".repeat(64),
    },
  };
  const full = readApproval(batch, "approved", null);
  const current = {
    next: "map",
    chunk: "c001",
    enabled: false,
    gateway_live: true,
    gateway_model: "approved",
    total_chunks: 2,
    validated_maps: 0,
  };
  assert.ok(scopeMatches(current, full));
  assert.equal(scopeMatches({ ...current, validated_maps: 1 }, full), false);
  for (const chunks of [[], ["c002"], ["c001", "c001"]]) {
    assert.throws(() =>
      readApproval(
        { ...batch, episode: { ...batch.episode, chunks } },
        "approved",
        null,
      ),
    );
  }
  assert.throws(() =>
    readSummaryStatus({
      next: "running",
      enabled: false,
      episode_run: {
        run_id: "a".repeat(32),
        completed: 4,
        total: 3,
        stopping: false,
      },
    }),
  );
  const approved = readApproval(data, "approved", null);
  const status = readSummaryStatus({
    enabled: false,
    gateway_model: "approved",
    gateway_live: true,
    next: "direct",
    chunk: null,
  });
  assert.equal(scopeMatches(status, approved), true);
  assert.equal(
    scopeMatches({ ...status, gateway_model: "other" }, approved),
    false,
  );
  assert.equal(
    scopeMatches({ ...status, gateway_live: false }, approved),
    false,
  );
  assert.throws(() =>
    readSummaryStatus({ ...status, gateway_live: undefined }),
  );
  assert.throws(() => readApproval(data, "approved", "medium"));
  for (const change of [
    { gateway_live: undefined },
    { endpoint: "https://key@example.org/v1/chat/completions" },
    { body_sha256: "" },
    { model: "other" },
    { response_format: "auto" },
    { provider: "other" },
  ]) {
    assert.throws(() => readApproval({ ...data, ...change }, "approved", null));
  }
});

test("Gateway usage preserves partial decimal counts and isolates damaged receipts", () => {
  const receipt = {
    state: "response_received",
    stage: "map",
    chunk: "c001",
    requested_model: "approved",
    elapsed_ms: 1,
    tokens: { prompt_tokens: "9007199254740993" },
  };
  const saved = { next: "export", enabled: false, gateway_usage: receipt };
  assert.deepEqual(readSummaryStatus(saved).gateway_usage, receipt);
  assert.deepEqual(
    readSummaryStatus({
      ...saved,
      gateway_usage: { ...receipt, tokens: { prompt_tokens: 3 } },
    }).gateway_usage,
    { state: "unavailable" },
  );
});

test("episode totals keep decimal counts exact and reject malformed receipts", () => {
  const status = { next: "export", enabled: false };
  const counts = {
    receipts: "3",
    prompt_tokens: "27021597764222979",
    completion_tokens: "0",
  };
  assert.deepEqual(
    readSummaryStatus({ ...status, gateway_totals: counts }).gateway_totals,
    counts,
  );
  assert.equal(readSummaryStatus(status).gateway_totals, null);
  for (const bad of [
    { state: "unavailable" },
    { ...counts, total_tokens: 0 },
    { ...counts, receipts: "0" },
    { ...counts, duration_ms: "NaN" },
    { ...counts, prompt_tokens: "-1" },
  ]) {
    assert.equal(
      readSummaryStatus({ ...status, gateway_totals: bad }).gateway_totals,
      "unavailable",
    );
  }
});

test("only show well-formed full episode estimates", () => {
  const input = { next: "direct", chunk: null, enabled: false };
  const estimate = {
    duration: "3:00:00",
    requests: 26,
    tokens: 346404,
    luna_reference_usd: "0.0870708",
  };
  const read = (value: unknown) =>
    readSummaryStatus({ ...input, gateway_estimate: value }).gateway_estimate;
  assert.deepEqual(read(estimate), estimate);
  for (const invalid of [
    { requests: 0 },
    { duration: "3:70:00" },
    { tokens: -1 },
    { luna_reference_usd: "free" },
  ])
    assert.equal(read({ ...estimate, ...invalid }), null);
});
