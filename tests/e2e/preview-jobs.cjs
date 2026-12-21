/* Test local transcription controls with an isolated synthetic inbox and fake ASR. */
"use strict";

const assert = require("node:assert/strict");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const url = new URL(process.argv[2]);
  assert.equal(url.hostname, "127.0.0.1");
  const browser = await chromium.launch({executablePath: process.env.CHROME_BINARY});
  try {
    const page = await browser.newPage({viewport: {width: 390, height: 880}, acceptDownloads: true});
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", (route) => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.href);
    const start = page.getByRole("button", {name: "開始轉錄"});
    await start.waitFor();
    assert(await start.isEnabled());
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    await start.press("Enter");
    const view = page.getByRole("button", {name: "查看逐字稿"});
    await view.waitFor();
    await view.click();
    await page.locator("#jobs-transcript").waitFor();
    assert.match(await page.locator("#jobs-text").textContent(), /<script>synthetic transcript<\/script>/);
    assert.equal(await page.locator("#jobs-transcript script").count(), 0);
    const download = page.waitForEvent("download");
    await page.getByRole("link", {name: "下載 JSON"}).click();
    assert.equal((await download).suggestedFilename(), "transcript.json");
    await page.reload();
    await view.waitFor();
    assert.equal(await start.count(), 0);
    assert.deepEqual(errors, []);
    console.log("Browser jobs: one start, completed transcript view/download, and reload passed.");
  } finally {
    await browser.close();
  }
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
