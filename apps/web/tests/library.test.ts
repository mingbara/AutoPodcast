import assert from "node:assert/strict";
import { test } from "node:test";
import {
  episodes,
  stageLabel,
  timestamp,
  waitingForSummary,
} from "../src/library.ts";

test("library preserves literal labels and rejects unknown route keys", () => {
  const workspace = `import-${"a".repeat(64)}`;
  const items = episodes(
    [
      { id: 0, title: "<script>題目</script>", show: "測試" },
      { id: -1, title: null, show: null },
    ],
    [
      { workspace: "../other", title: "other", state: "ready" },
      { workspace, title: null, state: "paused" },
    ],
  );
  assert.deepEqual(
    items.map(({ key }) => key),
    ["episode/0", `imports/${workspace}`],
  );
  assert.equal(items[0]?.title, "<script>題目</script>");
  assert.equal(items[1]?.title, "未命名單集（aaaaaaaa）");
});

test("library does not equate a saved transcript with a validated summary", () => {
  assert.equal(stageLabel("ready"), "已轉錄");
  assert.equal(stageLabel("pending"), "待轉錄");
  assert.equal(waitingForSummary("review_attempt"), "摘要需要覆核");
  assert.equal(waitingForSummary("direct"), "尚無已驗證的摘要");
  assert.equal(timestamp(20_999), "0:20");
});
