import assert from "node:assert/strict";
import { test } from "node:test";
import { importFromRoute } from "../src/library.ts";
import {
  jobControl,
  transcriptText,
  uploadReceipt,
} from "../src/local-jobs.ts";

const workspace = `import-${"a".repeat(64)}`;

test("only exact import routes and validated receipts become episode links", () => {
  for (const bad of [
    "../../elsewhere",
    `${workspace}?x=1`,
    `${workspace}/extra`,
  ]) {
    assert.equal(importFromRoute(`imports/${bad}`), undefined);
    assert.throws(() =>
      uploadReceipt({
        workspace: bad,
        state: "transcription_pending",
        inbox_moved: false,
      }),
    );
  }
  assert.equal(importFromRoute(`imports/${workspace}`), workspace);
  assert.deepEqual(
    uploadReceipt({
      workspace,
      state: "transcription_pending",
      inbox_moved: true,
    }),
    { workspace, moved: true },
  );
});

test("transcript view keeps literal text and refuses malformed segments", () => {
  assert.equal(
    transcriptText({
      segments: [{ raw_text: "<script>" }, { raw_text: "單集" }],
    }),
    "<script>\n\n單集",
  );
  for (const bad of [
    {},
    { segments: [null] },
    { segments: [{ raw_text: 42 }] },
  ]) {
    assert.throws(() => transcriptText(bad));
  }
});

test("job controls honor capability, active worker and cooperative pause", () => {
  assert.equal(jobControl("pending", false, false)?.disabled, true);
  assert.equal(jobControl("pending", true, true)?.disabled, true);
  assert.equal(jobControl("paused", true, false)?.label, "繼續轉錄");
  assert.equal(jobControl("running", true, true)?.action, "pause");
  assert.equal(jobControl("stopping", true, true), null);
  assert.equal(jobControl("ready", true, false), null);
});
