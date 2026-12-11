const assert = require("node:assert/strict");
const { writeFile } = require("node:fs/promises");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const [address, audio, release] = process.argv.slice(2);
  const url = new URL(address);
  assert.equal(url.hostname, "127.0.0.1");
  const root = new URL("../", url).href;
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BINARY });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
    const writes = [];
    const errors = [];
    page.setDefaultTimeout(9_000);
    page.on("pageerror", (error) => errors.push(error.name));
    await page.route("**/*", (route) => {
      const request = route.request();
      if (!request.url().startsWith(root)) {
        errors.push("unexpected destination");
        return route.abort();
      }
      if (request.method() === "POST") {
        const endpoint = request.url().slice(root.length);
        writes.push(endpoint.split("/").at(-1));
        assert.equal(request.headers()["x-autopodcast-import"], "1");
        assert.match(endpoint, /^(import|imports\/import-[a-f0-9]{64}\/(start|pause))$/);
      }
      return route.continue();
    });
    await page.goto(url.href);
    const file = page.getByLabel("音檔", { exact: true });
    const title = page.getByLabel("單集名稱（選填）");
    const upload = page.getByRole("button", { name: "匯入本機" });
    const opened = page.getByRole("link", { name: "開啟匯入的單集" });
    await file.setInputFiles({ name: "bad.wav", mimeType: "audio/wav", buffer: Buffer.from("not audio") });
    await title.fill("<本機 逐字測試>");
    await upload.press("Enter");
    await page.getByText("無法辨識為 MP3 或 WAV 音檔。", { exact: true }).waitFor();
    assert.equal(await title.inputValue(), "<本機 逐字測試>");
    await page.route("**/episodes.json", (route) => route.fulfill({ status: 503 }), { times: 1 });
    await file.setInputFiles(audio);
    await upload.click();
    await opened.waitFor();
    await page.getByText("無法更新單集庫。", { exact: false }).waitFor();
    const episode = new URL(await opened.getAttribute("href"), url.href).href;
    assert.deepEqual(writes, ["import", "import"]);
    await opened.click();
    await page.getByRole("button", { name: "開始轉錄" }).waitFor();
    await page.getByRole("link", { name: "回單集庫" }).click();

    // A duplicate submission is refused and never starts transcription.
    await file.setInputFiles(audio);
    await upload.click();
    await page.getByText("音檔可能已匯入", { exact: false }).waitFor();
    await page.getByRole("link", { name: "<本機 逐字測試> 待轉錄" }).click();
    const start = page.getByRole("button", { name: "開始轉錄" });
    await start.waitFor();
    assert.deepEqual(writes, ["import", "import", "import"]);
    let releaseStart;
    let heldStart;
    const hold = new Promise((resolve) => { releaseStart = resolve; });
    const entered = new Promise((resolve) => { heldStart = resolve; });
    // Keep the POST in flight without delivering it to the server yet.
    await page.route("**/start", async (route) => {
      heldStart();
      await hold;
      await route.fallback();
    }, { times: 1 });
    await start.press("Enter");
    await entered;
    await page.getByRole("link", { name: "回單集庫" }).click();
    await page.getByRole("link", { name: "<本機 逐字測試> 待轉錄" }).click();
    await start.waitFor();
    assert.equal(await start.isDisabled(), true);
    assert.deepEqual(writes, ["import", "import", "import"]);
    releaseStart();
    const pause = page.getByRole("button", { name: "暫停轉錄" });
    await pause.waitFor();
    await pause.click();
    await page.getByText("正在暫停；會先完成並保存目前的音訊視窗。").waitFor();
    await writeFile(release, "", { flag: "wx" });
    const resume = page.getByRole("button", { name: "繼續轉錄" });
    await resume.waitFor();
    await page.goto(episode);
    await resume.waitFor();
    assert.deepEqual(writes, ["import", "import", "import", "start", "pause"]);
    await resume.press("Enter");
    const view = page.getByRole("button", { name: "查看逐字稿" });
    await view.waitFor();
    await view.click();
    const text = page.getByLabel("已保存的逐字稿");
    await text.waitFor();
    assert.match(await text.textContent(), /<script>synthetic transcript<\/script>/);
    assert.equal(await text.locator("script").count(), 0);
    assert.equal(await page.locator("audio").count(), 0);
    const vtt = page.getByRole("link", { name: "下載 VTT" });
    await vtt.waitFor();
    assert.equal(await page.getByRole("link", { name: "下載 SRT" }).count(), 0);
    for (const kind of ["json", "vtt"]) {
      const download = page.waitForEvent("download");
      await page.getByRole("link", { name: `下載 ${kind.toUpperCase()}` }).click();
      assert.equal((await download).suggestedFilename(), `transcript.${kind}`);
    }
    for (const width of [320, 768, 1440]) {
      await page.setViewportSize({ width, height: 850 });
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    }
    if (process.env.REACT_SCREENSHOT) await page.screenshot({ path: process.env.REACT_SCREENSHOT });
    await page.reload();
    await view.waitFor();
    assert.deepEqual(writes, ["import", "import", "import", "start", "pause", "start"]);
    assert.deepEqual(errors, []);
    console.log("React jobs: import, duplicate refusal, pause/resume, literal transcript and downloads passed.");
  } finally {
    await browser.close();
  }
}

main().catch((error) => { console.error(error.message); process.exitCode = 1; });
