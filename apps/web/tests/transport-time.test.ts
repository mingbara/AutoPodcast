import assert from "node:assert/strict";
import { test } from "node:test";
import { clock, seekOffset } from "../src/transport-time.ts";

test("elapsed time stays readable for long episodes without rounding up", () => {
  assert.equal(clock(0), "00:00");
  assert.equal(clock(59.99), "00:59");
  assert.equal(clock(3723), "1:02:03");
});

test("seek arrows and page keys use distinct steps and leave Home and End native", () => {
  assert.deepEqual(
    ["ArrowLeft", "ArrowRight", "PageDown", "PageUp", "Home", "End"].map(
      seekOffset,
    ),
    [-5, 5, -30, 30, undefined, undefined],
  );
});
