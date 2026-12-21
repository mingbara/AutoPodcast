import assert from "node:assert/strict";
import { test } from "node:test";
import {
  decodeReply,
  encodeReply,
  readBoundedReply,
  isReviewStage,
  readRetained,
  replyDiagnostic,
  replyLimit,
} from "../src/recovery-api.ts";

const saved = {
  version: "a".repeat(64),
  stage: "review_map",
  chunk: "c001",
  max_bytes: replyLimit,
  issue: "quote_mismatch",
  quote_index: 0,
};

test("only a matching versioned review stage and chunk is recoverable", () => {
  assert.match(
    readRetained(saved, "review_map", "c001").diagnostic,
    /quotes\[0\]/,
  );
  assert.throws(() => readRetained(saved, "review_map", "c002"));
  assert.throws(() => readRetained(saved, "review_direct", null));
  assert.throws(() =>
    readRetained({ ...saved, version: "../elsewhere" }, "review_map", "c001"),
  );
  assert.throws(() =>
    readRetained({ ...saved, max_bytes: replyLimit + 1 }, "review_map", "c001"),
  );
  assert.equal(isReviewStage("review_attempt"), false);
  assert.doesNotMatch(
    replyDiagnostic({ issue: "quote_mismatch", quote_index: -1 }),
    /quotes\[/,
  );
});

test("streamed originals without a content length are cancelled at the limit", async () => {
  let cancelled = false;
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new Uint8Array(9));
    },
    cancel() {
      cancelled = true;
    },
  });
  await assert.rejects(readBoundedReply(stream, 8), /exceeds limit/);
  assert.equal(cancelled, true);
});

test("draft limits are checked in UTF-8 and decoding never replaces invalid bytes", () => {
  const draft = "「引文」";
  const bytes = encodeReply(draft, 12);
  assert.equal(decodeReply(bytes.buffer, 12), draft);
  assert.throws(() => encodeReply(draft, 11));
  assert.throws(() => encodeReply("", 12));
  assert.throws(() => decodeReply(Uint8Array.of(0xff).buffer, 12));
  assert.throws(() => decodeReply(bytes.buffer, 11));
});
