/* Test upload-only localhost mode using a synthetic MP3 and isolated import directory. */
"use strict";

const assert = require("node:assert/strict");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const url = new URL(process.argv[2]);
  assert.equal(url.hostname, "127.0.0.1");
  const browser = await chromium.launch({
    ...(process.env.CHROME_BINARY ? {executablePath: process.env.CHROME_BINARY} : {}),
  });
  try {
    const page = await browser.newPage({viewport: {width: 375, height: 850}});
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", (route) => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.href);
    await page.getByRole("heading", {name: "匯入音檔"}).waitFor();
    const file = page.getByLabel("Podcast 音檔");
    const title = page.getByLabel("單集名稱（選填）");
    const submit = page.getByRole("button", {name: "匯入本機"});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    for (const control of [file, title, submit]) {
      const box = await control.boundingBox();
      assert(box && box.width >= 44 && box.height >= 44);
    }
    await file.setInputFiles({name: "invalid.mp3", mimeType: "audio/mpeg", buffer: Buffer.from("not audio")});
    await submit.click();
    await page.getByText("無法辨識為 MP3 或 WAV 音檔。", {exact: true}).waitFor();
    await file.setInputFiles(process.argv[3]);
    await title.fill("本機測試 <script>");
    await submit.press("Enter");
    await page.getByText("已匯入本機，等待轉錄。", {exact: true}).waitFor();
    assert.match(await page.locator("#upload-workspace").textContent(), /^import-[0-9a-f]{64}$/);
    assert.equal(await page.locator(".episode-button").count(), 0);
    assert.equal(await page.locator("#player").getAttribute("src"), null);
    await file.setInputFiles(process.argv[3]);
    await submit.click();
    await page.getByText("相同音檔可能已匯入，或匯入目錄正在使用。請先檢查匯入目錄。", {exact: true}).waitFor();
    assert.deepEqual(errors, []);
    console.log("Browser import: invalid audio refusal, synthetic MP3 upload, duplicate refusal, and mobile controls passed.");
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
