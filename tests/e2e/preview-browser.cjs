/* Use a provisioned Playwright and a preview URL for two synthetic workspaces. */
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
    const page = await browser.newPage({viewport: {width: 1440, height: 960}});
    const errors = [];
    page.on("pageerror", (err) => errors.push(err.message));
    await page.route("**/*", (route) => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    await page.goto(url.href);
    await page.locator(".episode-button").first().waitFor();
    assert.equal(await page.locator(".episode-button").count(), 2);
    assert.equal(await page.locator("h1").textContent(), "從一杯咖啡開始");
    async function playAndSeek() {
      await page.waitForFunction(() => document.querySelector("audio").readyState >= 1);
      await page.locator("audio").evaluate(async (audio) => { await audio.play(); });
      await page.waitForFunction(() => document.querySelector("audio").currentTime > 0);
      await page.locator("audio").evaluate((audio) => audio.pause());
      await page.locator(".entry .citation").first().click();
      await page.waitForFunction(() => {
        const audio = document.querySelector("audio");
        return Math.abs(audio.currentTime - 20) < 0.05 && !audio.seeking;
      });
      assert.match(await page.locator(".segment.active").textContent(), /餘韻/);
    }
    await playAndSeek();
    if (process.env.PREVIEW_SCREENSHOT) await page.screenshot({path: process.env.PREVIEW_SCREENSHOT});
    await page.locator(".episode-button").nth(1).click();
    await page.locator(".entry .citation").first().waitFor();
    assert.equal(await page.locator("h1").textContent(), "<script>第二集</script>");
    assert.equal(await page.locator("main script").count(), 0);
    await playAndSeek();
    await page.setViewportSize({width: 390, height: 844});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    assert.deepEqual(errors, []);
    console.log("Browser preview: episode switch, actual WAV and MP3 playback, 20 s citation seek, literal text, and mobile width passed.");
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
