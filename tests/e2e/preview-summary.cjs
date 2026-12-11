/* Localhost end-to-end workflow with an injected ASR and Codex runner. */
"use strict";

const assert = require("node:assert/strict");
const {readFile} = require("node:fs/promises");
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const url = new URL(process.argv[2]);
  assert.equal(url.hostname, "127.0.0.1");
  const resume = process.argv[3] === "--view-validated";
  const openName = "查看摘要";
  const browser = await chromium.launch({executablePath: process.env.CHROME_BINARY});
  try {
    const page = await browser.newPage({viewport: {width: 420, height: 900}, acceptDownloads: true});
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", (route) => new URL(route.request().url()).origin === url.origin ? route.continue() : route.abort());
    let sends = 0;
    page.on("request", (request) => {
      if (request.method() === "POST" && request.url().endsWith("/send-summary")) sends++;
    });
    await page.goto(url.href);
    if (!resume) {
      await prepareAndSend(page, () => sends, openName, process.argv[4] === "--expect-running");
    } else {
      await page.getByRole("button", {name: "摘要與筆記", exact: true}).click();
    }
    await viewAndDownload(page, openName);
    const counts = page.locator("#summary-usage-counts");
    const expectedTokens = process.argv.find((arg) => arg.startsWith("--expect-tokens="))?.split("=")[1];
    if (expectedTokens) {
      await counts.waitFor();
      const total = new Intl.NumberFormat("zh-TW").format(BigInt(expectedTokens));
      const text = await counts.textContent();
      assert(text.includes(`共 ${total} tokens`));
      assert.match(text, /輸入.*快取命中.*輸出/);
    }
    if (process.argv.includes("--expect-unknown")) {
      await counts.waitFor();
      assert.match(await counts.textContent(), /未取得 token 數，不代表用量為 0/);
    }
    assert.equal(sends, resume ? 0 : 1);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
    assert.deepEqual(errors, []);
    console.log(resume ? "Browser summary: retained summary playback and Markdown download passed without sending." :
      "Browser summary: synthetic upload, transcription, per-request confirmation, citations, and Markdown download passed.");
  } finally {
    await browser.close();
  }
}

async function prepareAndSend(page, sends, openName, expectRunning) {
  await page.getByLabel("Podcast 音檔").setInputFiles(process.argv[3]);
  await page.getByLabel("單集名稱（選填）").fill("Synthetic preview");
  await page.getByRole("button", {name: "匯入本機"}).click();
  await page.getByRole("button", {name: "開始轉錄"}).click();
  await page.getByRole("button", {name: "摘要與筆記", exact: true}).click();
  await page.getByLabel("Codex 模型").fill("gpt-6-luna");
  await page.getByLabel("推理強度").selectOption("medium");
  await page.getByRole("button", {name: "預覽要送出的內容"}).click();
  const send = page.getByRole("button", {name: "確認並送出這一次"});
  await send.waitFor();
  assert.equal(sends(), 0);
  assert(await send.isDisabled());
  const scope = await page.locator("#summary-scope").textContent();
  assert.match(scope, /單一 chunk.*gpt-6-luna.*medium.*不含音檔/);
  assert.match(scope, process.argv.includes("--expect-standard") ? /Standard 速度/ : /預設速度/);
  await page.getByRole("checkbox", {name: /額外 credits 為 0/}).check();
  let captured;
  let release;
  const capturedStatus = new Promise((resolve) => { captured = resolve; });
  const releaseStatus = new Promise((resolve) => { release = resolve; });
  await page.route("**/summary", async (route) => {
    const stale = await route.fetch();
    captured();
    await releaseStatus;
    await route.fulfill({response: stale});
  }, {times: 1});
  await page.getByRole("button", {name: "更新摘要狀態"}).click();
  await capturedStatus;
  try {
    await send.click();
    await page.getByText("已受理，正在檢查或處理。這次請求不會自動重送。", {exact: true}).waitFor();
    assert(await page.getByRole("button", {name: openName}).isHidden());
    assert(await page.getByRole("link", {name: "下載 Obsidian 筆記"}).isHidden());
  } finally {
    release();
  }
  if (expectRunning) {
    await page.getByText("正在檢查或處理這次請求。不會自動重送。", {exact: true}).waitFor();
    assert(await page.getByRole("button", {name: openName}).isHidden());
    assert(await page.getByRole("link", {name: "下載 Obsidian 筆記"}).isHidden());
    console.log("Browser summary: in-flight controls remain hidden.");
  }
}

async function viewAndDownload(page, openName) {
  const open = page.getByRole("button", {name: openName});
  const stopped = page.getByText(/上次操作已停止|先前送出結果不明|回覆已保留|摘要狀態異常/);
  await open.or(stopped).first().waitFor({timeout: 715_000});
  assert(await open.isVisible(), "Summary stopped; do not resend");
  await open.click();
  const timestamps = page.getByRole("switch", {name: "顯示摘要時間點"});
  if (!await timestamps.isChecked()) await timestamps.press("Space");
  await page.locator(".entry .citation").first().waitFor();
  await page.getByRole("button", {name: "播放", exact: true}).click();
  await page.waitForFunction(() => document.querySelector("audio").currentTime > 0.1);
  await page.getByRole("button", {name: "暫停", exact: true}).click();
  await page.locator(".entry .citation").first().click();
  await page.waitForFunction(() => {
    const audio = document.querySelector("audio");
    return !audio.seeking && audio.currentTime < 0.05;
  });
  assert.equal(await page.locator(".segment.active").count(), 1);
  const download = page.waitForEvent("download");
  await page.getByRole("link", {name: "下載 Obsidian 筆記"}).click();
  const note = await download;
  assert.equal(note.suggestedFilename(), "Podcast.md");
  const text = await readFile(await note.path(), "utf8");
  assert.match(text, /\[\[#\^seg-1\|/);
  assert.match(text, /Synthetic preview/);
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
