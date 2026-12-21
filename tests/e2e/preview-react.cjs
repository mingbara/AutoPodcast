const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

const [url] = process.argv.slice(2);
const title = "<script>夜間測試</script>";
const pending = "尚未轉錄的單集";

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BINARY });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
    page.setDefaultTimeout(8_000);
    const unwanted = [];
    page.on("request", (request) => {
      const target = request.url();
      if (!target.startsWith(new URL("../", url).href) || request.method() !== "GET") {
        unwanted.push(request.method());
      }
    });
    page.on("pageerror", (error) => unwanted.push(error.name));
    page.on("console", (message) => {
      if (message.text().includes("Content Security Policy")) unwanted.push("CSP");
    });
    // Model a catalog snapshot taken before the native preview finished processing.
    let stale = true;
    await page.route(/\/imports\.json(?:\?|$)/, async (route) => {
      if (!stale) return route.continue();
      const response = await route.fetch();
      const catalog = await response.json();
      for (const row of catalog.items) if (row.title === title) row.state = "pending";
      await route.fulfill({ response, json: catalog });
    });
    await page.goto(url);
    await page.getByRole("link", { name: `${title} 待轉錄` }).click();
    await page.getByText("待轉錄。", { exact: false }).waitFor();
    assert.equal(await page.locator("audio").count(), 0);
    stale = false;
    await page.getByRole("button", { name: "重新整理" }).click();
    await page.getByRole("heading", { name: "原始逐字稿" }).waitFor();
    await page.getByRole("link", { name: "回單集庫" }).click();
    const episode = page.getByRole("link", { name: `${title} 已轉錄` });
    await episode.waitFor();
    assert.equal(await page.locator("script").count(), 1);
    await page.getByRole("link", { name: `${pending} 待轉錄` }).click();
    await page.getByRole("heading", { name: pending }).waitFor();
    await page.getByText("待轉錄。", { exact: false }).waitFor();
    assert.equal(await page.locator("audio").count(), 0);
    await page.getByRole("link", { name: "回單集庫" }).click();
    await page.getByRole("link", { name: "等待摘要 已轉錄" }).click();
    await page.getByText("摘要需要覆核。", { exact: false }).waitFor();
    assert.equal(await page.locator("audio").count(), 0);
    assert.equal(await page.getByRole("region", { name: "摘要", exact: true }).count(), 0);
    await page.getByRole("link", { name: "回單集庫" }).click();

    let resume;
    const hold = new Promise((resolve) => { resume = resolve; });
    await page.route("**/imports/*/audio", async (route) => {
      await hold;
      await route.continue();
    });
    await episode.focus();
    await page.keyboard.press("Enter");
    await page.getByRole("heading", { name: title }).waitFor();
    await page.waitForFunction((name) => document.activeElement.matches("h1") && document.activeElement.textContent === name, title);
    const audio = page.locator("audio");
    const deck = page.getByRole("region", { name: "單集播放器" });
    const position = deck.getByRole("slider", { name: "播放位置" });
    const volume = deck.getByRole("slider", { name: "音量" });
    const rate = deck.getByRole("combobox", { name: "播放速度" });
    const mute = deck.getByRole("button", { name: "靜音" });
    const play = deck.getByRole("button", { name: "播放", exact: true });
    const pause = deck.getByRole("button", { name: "暫停", exact: true });
    await play.waitFor();
    assert.equal(await audio.evaluate((player) => player.controls), false);
    assert.equal(await position.isDisabled(), true);
    await play.press("Enter");
    await pause.waitFor();
    await pause.press("Enter");
    await play.waitFor();
    assert.equal(await deck.getByRole("alert").count(), 0);
    const summary = page.getByRole("region", { name: "摘要", exact: true });
    const timestamps = summary.getByRole("switch", { name: "顯示摘要時間點" });
    const citation = summary.getByRole("button", { name: "跳到 0:20" }).first();
    const transcriptTime = page.getByRole("region", { name: "原始逐字稿" }).getByRole("button", { name: "跳到 0:20" });
    await transcriptTime.waitFor();
    assert.equal(await timestamps.isChecked(), false);
    assert.equal(await summary.getByRole("button").count(), 0);
    const paragraph = summary.locator(".entry p").first();
    const original = await paragraph.textContent();
    await timestamps.press("Space");
    await citation.waitFor();
    assert.equal(await timestamps.evaluate((input) => getComputedStyle(input).outlineStyle), "solid");
    await timestamps.press("Space");
    await citation.waitFor({ state: "hidden" });
    assert.equal(await paragraph.textContent(), original);
    assert.equal(await transcriptTime.isVisible(), true);
    await timestamps.press("Space");
    await citation.focus();
    await page.keyboard.press("Enter");
    assert.equal(await audio.evaluate((player) => player.readyState), 0);
    assert.equal(await page.locator("#raw-segment-2").getAttribute("aria-current"), "true");
    assert.equal(await page.evaluate(() => document.activeElement.closest("li").id), "raw-segment-2");
    assert.ok((await citation.boundingBox()).height >= 44);
    resume();
    await page.waitForFunction(() => Math.abs(document.querySelector("audio").currentTime - 20) < 0.2);
    assert.equal(await audio.evaluate((player) => player.paused), true);
    await position.press("Home");
    await position.press("ArrowRight");
    await page.waitForFunction(() => Math.abs(document.querySelector("audio").currentTime - 5) < 0.05);
    assert.match(await position.getAttribute("aria-valuetext"), /^00:05，總長 00:2\d$/);
    await position.press("PageDown");
    await page.waitForFunction(() => document.querySelector("audio").currentTime === 0);
    await mute.press("Enter");
    assert.equal(await mute.getAttribute("aria-pressed"), "true");
    await volume.press("ArrowLeft");
    await page.waitForFunction(() => document.querySelector("audio").volume === 0.95 && !document.querySelector("audio").muted);
    await rate.selectOption("1.5");
    assert.equal(await audio.evaluate((player) => player.playbackRate), 1.5);
    await play.press("Enter");
    await page.waitForFunction(() => document.querySelector("audio").currentTime > 0.2);
    await pause.click();
    assert.equal(await audio.evaluate((player) => player.paused), true);
    for (const width of [320, 360, 768, 1280, 1440]) {
      await page.setViewportSize({ width, height: 850 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      for (const control of [play, position, mute, volume, rate]) {
        const box = await control.boundingBox();
        assert.ok(box.width >= 44 && box.height >= 44);
      }
    }
    if (process.env.REACT_SCREENSHOT) {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: process.env.REACT_SCREENSHOT, fullPage: true });
    }
    // If a newer click arrives during metadata delivery, it must beat the queued one.
    let releaseLatest;
    const latestHold = new Promise((resolve) => { releaseLatest = resolve; });
    await page.unroute("**/imports/*/audio");
    await page.route("**/imports/*/audio", async (route) => {
      await latestHold;
      await route.continue();
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await citation.waitFor();
    assert.equal(await timestamps.isChecked(), true);
    await citation.click();
    await audio.evaluate((player) => {
      player.addEventListener("loadedmetadata", () => {
        document.querySelector("#raw-segment-1 button").click();
      }, { capture: true, once: true });
    });
    releaseLatest();
    await page.waitForFunction(() => {
      const player = document.querySelector("audio");
      return player.readyState >= 1 && document.querySelector("#raw-segment-1").getAttribute("aria-current") === "true";
    });
    assert.ok((await audio.evaluate((player) => player.currentTime)) < 0.2);
    await page.getByRole("heading", { name: title }).waitFor();
    await page.getByRole("heading", { name: "原始逐字稿" }).waitFor();
    await page.unroute("**/imports/*/audio");
    await page.route("**/imports/*/audio", (route) => route.fulfill({ status: 404 }));
    await page.reload({ waitUntil: "domcontentloaded" });
    await deck.getByRole("alert").waitFor();
    assert.equal(await play.isDisabled(), true);
    assert.equal(await position.isDisabled(), true);
    await page.unroute("**/imports/*/audio");
    let releaseSource;
    const sourceHold = new Promise((resolve) => { releaseSource = resolve; });
    await page.route("**/imports/*/audio", async (route) => {
      await sourceHold;
      await route.abort();
    });
    try {
      await page.reload({ waitUntil: "domcontentloaded" });
      await citation.click();
      assert.equal(await audio.evaluate((player) => player.readyState), 0);
      await page.getByRole("link", { name: "回單集庫" }).click();
      await page.getByRole("link", { name: /測試原音 WAV/ }).click();
      await position.waitFor();
      await page.waitForFunction(() => document.querySelector("audio")?.readyState >= 1);
      assert.equal(await audio.evaluate((player) => player.currentTime), 0);
      assert.equal(await deck.getByRole("alert").count(), 0);
    } finally {
      releaseSource();
    }
    // Simulate an environment whose media volume is controlled by the device.
    await page.addInitScript(() => {
      Object.defineProperty(HTMLMediaElement.prototype, "volume", { get: () => 1, set: () => {} });
    });
    await page.reload({ waitUntil: "domcontentloaded" });
    await deck.getByText("使用裝置音量").waitFor();
    assert.equal(await volume.count(), 0);
    await play.click();
    await page.waitForFunction(() => document.querySelector("audio").currentTime > 0.1);
    await pause.click();
    await page.getByRole("link", { name: "原生預覽" }).click();
    await page.locator('script[src="app.js"]').waitFor({ state: "attached" });
    assert.deepEqual(unwanted, []);
  } finally {
    await browser.close();
  }
  console.log("React library: pending and completed imports, native fallback, delayed citation seek, playback and narrow layout passed.");
}

main().catch((error) => { console.error(error.message); process.exitCode = 1; });
