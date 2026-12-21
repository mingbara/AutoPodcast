/* Offline recovery of a single synthetic retained direct reply. */
"use strict";

const assert = require("node:assert/strict");
const {readFile} = require("node:fs/promises");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const url = new URL(process.argv[2]);
  assert.equal(url.hostname, "127.0.0.1");
  const browser = await chromium.launch({executablePath: process.env.CHROME_BINARY});
  try {
    const page = await browser.newPage({viewport: {width: 375, height: 820}, acceptDownloads: true});
    const errors = [];
    const posts = [];
    page.on("pageerror", (error) => errors.push(error.name));
    page.on("request", (request) => { if (request.method() === "POST") posts.push(new URL(request.url()).pathname); });
    await page.route("**/*", (route) => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.href);
    await page.getByRole("button", {name: "摘要與筆記", exact: true}).click();
    const status = page.locator("#recovery-status");
    const diagnostic = /第 1 條引文.*不符合/;
    await status.getByText(diagnostic).waitFor();
    const originalDownload = page.waitForEvent("download");
    await page.getByRole("link", {name: "下載原始回覆"}).click();
    const artifact = await originalDownload;
    assert.equal(artifact.suggestedFilename(), "Codex-response.json");
    const original = await readFile(await artifact.path(), "utf8");
    await page.getByRole("button", {name: "開啟修正副本"}).click();
    const text = page.getByLabel("修正後的 JSON");
    await text.waitFor();
    assert.equal(await text.inputValue(), original);
    const submit = page.getByRole("button", {name: "驗證並匯入"});
    const invalid = page.waitForResponse((res) => res.request().method() === "POST" && res.status() === 422);
    await submit.click();
    await invalid;
    await status.getByText(diagnostic).waitFor();
    const corrected = JSON.parse(original);
    corrected.quotes[0].quote = "Synthetic evidence";
    await page.getByLabel("載入 JSON 檔").setInputFiles({name: "corrected.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(corrected))});
    const draft = JSON.stringify(corrected);
    await page.waitForFunction((value) => document.querySelector("#recovery-json").value === value, draft);
    await page.route(/\/recovery\/[0-9a-f]{64}$/, async (route) => {
      if (route.request().method() === "POST") await route.fulfill({status: 409});
      else await route.continue();
    }, {times: 1});
    await submit.click();
    await status.getByText(/保留回覆可能已變更/).waitFor();
    await page.getByRole("button", {name: "更新摘要狀態"}).click();
    await status.getByText(/先複製舊稿/).waitFor();
    assert.equal(await text.inputValue(), draft);
    assert(await submit.isDisabled());
    await page.getByRole("button", {name: "開啟修正副本"}).click();
    await page.waitForFunction((value) => document.querySelector("#recovery-json").value === value, original);
    await text.fill(draft);
    // The server publishes, but the browser never receives the acknowledgement.
    await page.route(/\/recovery\/[0-9a-f]{64}$/, async (route) => {
      if (route.request().method() !== "POST") return route.continue();
      assert.equal((await route.fetch()).status(), 200);
      await route.abort("failed");
    }, {times: 1});
    await submit.click();
    await status.getByText(/未能確認匯入結果/).waitFor();
    await page.getByRole("button", {name: "更新摘要狀態"}).click();
    const previous = page.getByLabel("上一個步驟的 JSON");
    await previous.waitFor();
    assert.equal(await previous.inputValue(), draft);
    assert.equal(await previous.getAttribute("readonly"), "");
    assert(await submit.isHidden());
    await page.getByRole("button", {name: "查看摘要"}).click();
    const timestamps = page.getByRole("switch", {name: "顯示摘要時間點"});
    if (!await timestamps.isChecked()) await timestamps.press("Space");
    const citation = page.locator(".entry .citation").first();
    await citation.click();
    assert.equal(await page.locator(".segment.active").count(), 1);
    const noteDownload = page.waitForEvent("download");
    await page.getByRole("link", {name: "下載 Obsidian 筆記"}).click();
    const note = await noteDownload;
    assert.match(await readFile(await note.path(), "utf8"), /\[\[#\^seg-1\|/);
    assert.equal(posts.length, 3);
    assert(posts.every((path) => /\/recovery\/[0-9a-f]{64}$/.test(path)));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    assert.deepEqual(errors, []);
    console.log("Browser recovery: quote diagnosis, original download, invalid refusal, corrected import, citation and note passed without a provider.");
  } finally {
    await browser.close();
  }
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
