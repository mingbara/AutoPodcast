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
    const timestamps = page.getByRole("switch", {name: "顯示摘要時間點"});
    const citations = page.locator(".entry .citation");
    await page.locator(".segment .citation").first().waitFor();
    assert.equal(await timestamps.isChecked(), false);
    assert.equal(await citations.filter({visible: true}).count(), 0);
    const paragraph = page.locator(".entry p").first();
    const original = await paragraph.textContent();
    await timestamps.press("Space");
    await citations.first().waitFor();
    assert.equal(await page.locator(".switch-track").evaluate((track) => getComputedStyle(track).outlineStyle), "solid");
    await timestamps.press("Space");
    await citations.first().waitFor({state: "hidden"});
    assert.equal(await paragraph.textContent(), original);
    assert.equal(await page.locator(".segment .citation").first().isVisible(), true);
    await timestamps.press("Space");
    await page.reload();
    await citations.first().waitFor();
    assert.equal(await timestamps.isChecked(), true);
    async function playAndSeek() {
      const play = page.getByRole("button", {name: "播放", exact: true});
      await play.click();
      await page.waitForFunction(() => document.querySelector("audio").currentTime > 0);
      await page.getByRole("button", {name: "暫停", exact: true}).click();
      const mute = page.getByRole("button", {name: "靜音", exact: true});
      await mute.click();
      await page.waitForFunction(() => document.querySelector("#mute-toggle").getAttribute("aria-pressed") === "true");
      await mute.click();
      await page.waitForFunction(() => document.querySelector("#mute-toggle").getAttribute("aria-pressed") === "false");
      const volume = page.getByRole("slider", {name: "音量"});
      await volume.press("End");
      await volume.press("ArrowLeft");
      await page.waitForFunction(() => Math.abs(document.querySelector("audio").volume - 0.95) < 0.001);
      const slider = page.getByRole("slider", {name: "播放位置"});
      await slider.focus();
      await slider.press("Home");
      await slider.press("ArrowRight");
      await page.waitForFunction(() => Math.abs(document.querySelector("audio").currentTime - 5) < 0.05);
      const citation = page.locator(".entry .citation").first();
      await citation.focus();
      await citation.press("Enter");
      await page.waitForFunction(() => {
        const audio = document.querySelector("audio");
        return Math.abs(audio.currentTime - 20) < 0.05 && !audio.seeking;
      });
      const activeSource = page.locator(".segment.active button[aria-current=location]");
      assert.equal(await activeSource.textContent(), "00:20");
      assert.match(await page.locator(".segment.active").textContent(), /餘韻/);
      assert.equal(await page.locator("#elapsed").textContent(), "00:20");
    }
    await playAndSeek();
    if (process.env.PREVIEW_SCREENSHOT) await page.screenshot({path: process.env.PREVIEW_SCREENSHOT});
    await page.locator(".episode-button").nth(1).click();
    await page.locator(".entry .citation").first().waitFor();
    assert.equal(await page.locator("h1").textContent(), "<script>第二集</script>");
    assert.equal(await page.locator("main script").count(), 0);
    assert.equal(await page.locator(".segment.active").count(), 0);
    await playAndSeek();
    for (const width of [375, 768, 1024, 1440]) {
      await page.setViewportSize({width, height: 900});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      for (const selector of [".episode-button", ".entry .citation", "#play-toggle", "#mute-toggle", "#seek", "#volume"]) {
        const box = await page.locator(selector).first().boundingBox();
        assert(box && box.width >= 44 && box.height >= 44, `${selector} too small at ${width}px`);
      }
    }
    assert.deepEqual(errors, []);
    const delayed = await browser.newPage();
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    await delayed.route("**/episode/0/audio", async (route) => { await gate; await route.continue(); });
    try {
      await delayed.goto(url.href);
      const play = delayed.getByRole("button", {name: "播放", exact: true});
      await play.click();
      assert.equal(await delayed.locator("audio").evaluate((audio) => audio.readyState), 0);
      await delayed.getByRole("button", {name: "暫停", exact: true}).click();
      const delayedSwitch = delayed.getByRole("switch", {name: "顯示摘要時間點"});
      if (!await delayedSwitch.isChecked()) await delayedSwitch.press("Space");
      await delayed.locator(".entry .citation").first().click();
      assert.equal(await delayed.locator(".segment.active button[aria-current=location]").textContent(), "00:20");
      assert.equal(await delayed.locator("audio").evaluate((audio) => audio.readyState), 0);
      release();
      await delayed.waitForFunction(() => {
        const audio = document.querySelector("audio");
        return audio.readyState >= 1 && !audio.seeking && Math.abs(audio.currentTime - 20) < 0.05;
      });
      assert.equal(await delayed.locator("#status").textContent(), "");
    } finally {
      release();
      await delayed.close();
    }
    console.log("Browser preview: WAV/MP3, volume, keyboard seek and citations, delayed playback and citation seeking, episode switch, literal text, and responsive controls passed.");
  } finally {
    await browser.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
