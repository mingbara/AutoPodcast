import assert from "node:assert/strict";
import { test } from "node:test";
import { listing, read } from "../src/reader-api.ts";

test("search preserves literal delimiters and cursor", () => {
  const params = new URLSearchParams(listing("咖啡&after=other#%", "actual"));
  assert.equal(params.get("q"), "咖啡&after=other#%");
  assert.equal(params.get("after"), "actual");
});
test("reader refuses redirects, keeps credentials out of URLs and expires on denial", async (t) => {
  let seconds = 100;
  t.mock.method(
    globalThis,
    "fetch",
    async (path: string, options: RequestInit) => {
      assert.equal(path, "/v1/library");
      assert.equal(options.redirect, "error");
      assert.equal(options.cache, "no-store");
      return new Response(null, { status: 403 });
    },
  );
  await assert.rejects(
    read("private", "", new AbortController().signal, (v) => (seconds = v)),
  );
  assert.equal(seconds, 0);
});

test("slow responses cannot extend an expired grant", async (t) => {
  let clock = 0;
  let seconds = 20;
  t.mock.method(performance, "now", () => clock);
  t.mock.method(globalThis, "fetch", async () => {
    clock = 2000;
    return Response.json({ ttl: 1 });
  });
  await assert.rejects(
    read("private", "", new AbortController().signal, (v) => (seconds = v)),
  );
  assert.equal(seconds, 0);
});
