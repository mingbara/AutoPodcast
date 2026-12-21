const assert = require("node:assert/strict");
const { readFile } = require("node:fs/promises");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const url = new URL(process.argv[2]);
  assert.equal(url.hostname, "127.0.0.1");
  const root = new URL("../", url).href;
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BINARY });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 820 } });
    page.setDefaultTimeout(8_000);
    const errors = [];
    const writes = [];
    page.on("pageerror", (error) => errors.push(error.name));
    page.on("request", (request) => {
      if (request.method() === "POST") writes.push(request.url().slice(root.length));
    });
    await page.route("**/*", (route) => {
      if (!route.request().url().startsWith(root)) {
        errors.push("unexpected destination");
        return route.abort();
      }
      return route.continue();
    });
    await page.goto(url.href);
    await page.getByRole("link", { name: /結果不明測試/ }).click();
    await page.getByText(/先前送出結果不明/).waitFor();
    const recovery = page.getByRole("region", { name: "離線復原摘要" });
    assert.equal(await recovery.count(), 0);
    assert.equal(await page.getByRole("button", { name: "預覽要送出的內容" }).count(), 0);
    await page.getByRole("link", { name: "回單集庫" }).click();
    await page.getByRole("link", { name: /引文修正測試/ }).click();
    const diagnostic = /第 1 條引文.*不符合/;
    await recovery.getByText(diagnostic).waitFor();
    const originalDownload = page.waitForEvent("download");
    await recovery.getByRole("link", { name: "下載原始回覆" }).click();
    const artifact = await originalDownload;
    assert.equal(artifact.suggestedFilename(), "Codex-response.json");
    const original = await readFile(await artifact.path(), "utf8");
    const open = recovery.getByRole("button", { name: "開啟修正副本" });
    await open.press("Enter");
    const text = recovery.getByLabel("修正後的 JSON");
    await text.waitFor();
    assert.equal(await text.inputValue(), original);
    assert.equal(await text.evaluate((input) => input === document.activeElement), true);
    const submit = recovery.getByRole("button", { name: "驗證並匯入" });
    const invalid = page.waitForResponse((res) => res.request().method() === "POST" && res.status() === 422);
    await submit.click();
    await invalid;
    await recovery.locator("#recovery-operation").getByText(diagnostic).waitFor();
    assert.equal(await text.inputValue(), original);
    const corrected = JSON.parse(original);
    corrected.quotes[0].quote = "Synthetic evidence";
    const draft = JSON.stringify(corrected);
    await recovery.getByLabel("載入 JSON 檔").setInputFiles({ name: "corrected.json", mimeType: "application/json", buffer: Buffer.from(draft) });
    await page.waitForFunction((value) => document.querySelector("#recovery-draft")?.value === value, draft);
    const refresh = page.getByRole("button", { name: "更新摘要狀態" });
    const previous = recovery.getByLabel("上一個版本的 JSON");
    await page.route(/\/recovery\/[a-f0-9]{64}$/, async (route) => {
      if (route.request().method() === "POST") return route.fulfill({ status: 409 });
      return route.fallback();
    }, { times: 1 });
    await submit.click();
    await recovery.getByText(/保留回覆可能已變更/).waitFor();
    await refresh.click();
    await previous.waitFor();
    assert.equal(await previous.inputValue(), draft);
    assert.equal(await submit.count(), 0);
    await page.route(/\/recovery\/[a-f0-9]{64}$/, async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      return route.fulfill({ status: 200, body: Buffer.from([0xff]) });
    }, { times: 1 });
    await open.click();
    await recovery.getByText(/無法讀取原始回覆/).waitFor();
    assert.equal(await text.inputValue(), "");
    assert.equal(await previous.inputValue(), draft);
    // Reading an untouched original again must not displace the archived edit.
    for (let i = 0; i < 2; i++) {
      await refresh.click();
      await open.click();
      await text.waitFor();
      assert.equal(await text.inputValue(), original);
      assert.equal(await previous.inputValue(), draft);
    }
    await text.fill(draft);

    // A remount must neither inherit the draft nor race a still-pending import.
    let markEntered;
    let releaseHeld;
    const entered = new Promise((resolve) => { markEntered = resolve; });
    const hold = new Promise((resolve) => { releaseHeld = resolve; });
    await page.route(/\/recovery\/[a-f0-9]{64}$/, async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      markEntered();
      await hold;
      await route.abort("failed");
    }, { times: 1 });
    await submit.click();
    await entered;
    await page.getByRole("link", { name: "回單集庫" }).click();
    await page.getByRole("link", { name: /結果不明測試/ }).click();
    await page.getByText(/先前送出結果不明/).waitFor();
    assert.equal(await recovery.count(), 0);
    await page.getByRole("link", { name: "回單集庫" }).click();
    await page.getByRole("link", { name: /引文修正測試/ }).click();
    await open.click();
    assert.equal(await text.inputValue(), original);
    await text.fill(draft);
    await submit.click();
    await recovery.getByText(/另一筆匯入尚在確認/).waitFor();
    const failed = page.waitForEvent("requestfailed", (request) => request.method() === "POST");
    releaseHeld();
    await failed;
    await refresh.click();
    await open.click();
    await text.fill(draft);
    // Publish in Python, but let the acknowledgement fail in the browser.
    await page.route(/\/recovery\/[a-f0-9]{64}$/, async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      assert.equal((await route.fetch()).status(), 200);
      await route.abort("failed");
    }, { times: 1 });
    await submit.click();
    await recovery.getByText(/未能確認匯入結果/).waitFor();
    await refresh.click();
    const note = page.getByRole("link", { name: "下載 Obsidian 筆記" });
    await note.waitFor();
    assert.equal(await previous.inputValue(), draft);
    assert.equal(await previous.getAttribute("readonly"), "");
    assert.equal(await submit.count(), 0);
    await page.getByRole("switch", { name: "顯示摘要時間點" }).press("Space");
    await page.getByRole("region", { name: "摘要", exact: true }).getByRole("button", { name: "跳到 0:00" }).first().click();
    assert.equal(await page.locator("#raw-segment-1").getAttribute("aria-current"), "true");
    const download = page.waitForEvent("download");
    await note.click();
    assert.match(await readFile(await (await download).path(), "utf8"), /\[\[#\^seg-1\|/);
    assert.equal(writes.length, 4);
    assert(writes.every((path) => /^imports\/import-[a-f0-9]{64}\/recovery\/[a-f0-9]{64}$/.test(path)));
    for (const width of [320, 768, 1440]) {
      await page.setViewportSize({ width, height: 820 });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
    assert.deepEqual(errors, []);
    console.log("React recovery: unknown delivery stops, stale and uncertain drafts stay read-only, citation and Markdown passed offline.");
  } finally {
    await browser.close();
  }
}

main().catch((error) => { console.error(error.message); process.exitCode = 1; });
