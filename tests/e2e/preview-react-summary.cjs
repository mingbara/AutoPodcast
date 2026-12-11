const assert = require("node:assert/strict");
const { readFile, writeFile } = require("node:fs/promises");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const [address, release] = process.argv.slice(2);
  const url = new URL(address);
  assert.equal(url.hostname, "127.0.0.1");
  const root = new URL("../", url).href;
  const browser = await chromium.launch({ executablePath: process.env.CHROME_BINARY });
  try {
    const page = await browser.newPage({ viewport: { width: 360, height: 820 } });
    page.setDefaultTimeout(10_000);
    const writes = [];
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.name));
    await page.route("**/*", (route) => {
      const request = route.request();
      if (!request.url().startsWith(root)) {
        errors.push("unexpected destination");
        return route.abort();
      }
      if (request.method() === "POST") {
        assert.equal(request.headers()["x-autopodcast-import"], "1");
        writes.push(request.url().split("/").at(-1));
      }
      return route.continue();
    });
    await page.goto(url.href);
    const select = async (title) => page.getByRole("link", { name: new RegExp(title) }).click();
    const back = async () => page.getByRole("link", { name: "回單集庫" }).click();
    await select("單集測試");
    const panel = page.getByRole("region", { name: "摘要與筆記" });
    const prepare = panel.getByRole("button", { name: "預覽要送出的內容" });
    const send = panel.getByRole("button", { name: "確認並送出這一次" });
    const model = panel.getByLabel("Codex 模型");
    const effort = panel.getByLabel("推理強度");
    const billing = panel.getByRole("checkbox", { name: /額外 credits 為 0/ });
    const note = panel.getByRole("link", { name: "下載 Obsidian 筆記" });
    const usage = panel.getByRole("region", { name: "最近一筆 Codex 用量" });
    async function download() {
      const saved = page.waitForEvent("download");
      await note.click();
      const artifact = await saved;
      assert.equal(artifact.suggestedFilename(), "Podcast.md");
      assert.match(await readFile(await artifact.path(), "utf8"), /\[\[#\^seg-1\|/);
    }
    if (!release) {
      await note.waitFor();
      assert.equal(await prepare.count(), 0);
      assert.match(await usage.innerText(), /共 580 tokens.*快取命中 25/);
      await download();
      assert.deepEqual(writes, []);
      assert.deepEqual(errors, []);
      console.log("React summary: saved tokens and Markdown read without provider or writes.");
      return;
    }
    async function scope(expected) {
      await model.fill("gpt-6-luna");
      await effort.selectOption("medium");
      await prepare.click();
      await billing.waitFor();
      assert.equal(await send.isDisabled(), true);
      assert.match(await panel.locator(".summary-consent").innerText(), expected);
      assert.match(await panel.locator(".summary-consent").innerText(), /gpt-6-luna.*medium.*Standard.*bytes/);
      assert.match(await panel.locator(".summary-consent").innerText(), /不含音檔/);
    }
    await scope(/整集單一 chunk/);
    assert.deepEqual(writes, ["prepare-summary"]);
    await billing.check();
    await effort.selectOption("high");
    assert.equal(await send.count(), 0);
    await scope(/整集單一 chunk/);
    if (process.env.REACT_SCREENSHOT) await panel.screenshot({ path: process.env.REACT_SCREENSHOT });
    await billing.check();
    const nativeRoute = new URL(page.url()).hash;
    // The backend accepts but the POST acknowledgement is intentionally lost.
    await page.route("**/send-summary", async (route) => {
      assert.equal(route.request().postDataJSON().included_only, true);
      const upstream = await route.fetch();
      assert.equal(upstream.status(), 202);
      writes.push("send-summary");
      await route.abort("failed");
    }, { times: 1 });
    await send.click();
    await panel.getByText(/未能確認送出結果/).waitFor();
    await back();
    // The inbox may omit the label under the running worker's exclusive lock.
    await page.locator(`a[href="${nativeRoute}"]`).click();
    assert.equal(new URL(page.url()).hash, nativeRoute);
    await panel.getByText(/摘要處理中/).waitFor();
    assert.equal(await prepare.count(), 0);
    assert.equal(await note.count(), 0);
    assert.equal(await page.locator("audio").count(), 0);
    await writeFile(release, "", { flag: "wx" });
    await note.waitFor();
    assert.match(await usage.innerText(), /共 580 tokens.*快取命中 25/);
    await download();
    await page.getByRole("switch", { name: "顯示摘要時間點" }).press("Space");
    await page.getByRole("region", { name: "摘要", exact: true }).getByRole("button", { name: "跳到 0:00" }).first().click();
    assert.equal(await page.locator("#raw-segment-1").getAttribute("aria-current"), "true");
    await page.reload();
    await note.waitFor();
    assert.deepEqual(writes, ["prepare-summary", "prepare-summary", "send-summary"]);
    await back();
    await select("分段測試");
    for (const step of [/chunk.*c001/, /chunk.*c002/, /已驗證的分段摘要/]) {
      await scope(step);
      await billing.check();
      await send.click();
      await send.waitFor({ state: "detached" });
    }
    await note.waitFor();
    await download();
    assert.equal(writes.filter((write) => write === "send-summary").length, 4);
    assert.deepEqual(errors, []);
    console.log("React summary: exact direct/map/reduce confirmation, lost acknowledgement, receipts, citations and Markdown passed with fake provider.");
  } finally {
    await browser.close();
  }
}

main().catch((error) => { console.error(error.message); process.exitCode = 1; });
